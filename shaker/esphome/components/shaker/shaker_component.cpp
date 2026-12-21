#include "shaker_component.h"

#include <algorithm>
#include <cmath>
#include <cstring>
#include <string>

#include <esp_timer.h>

#include "esphome/core/automation.h"
#include "esphome/core/base_automation.h"
#include "esphome/core/hal.h"
#include "esphome/core/log.h"

#ifdef USE_API
#include "esphome/components/api/api_server.h"
#endif

namespace esphome {
namespace shaker_device {

static const char *const TAG = "shaker";
// Audio task priority: above the loop task, below WiFi
static constexpr UBaseType_t AUDIO_PRIORITY = 18;
static constexpr uint32_t AUDIO_STACK = 4096;
// Status sensors publish every second; the log line every LOG_TICKS of them
static constexpr uint32_t STATUS_INTERVAL_MS = 1000;
static constexpr uint32_t LOG_TICKS = 10;
static const char *const QUIET_NAMES[] = {"off", "on", "auto"};
// The playing test frequency publishes this often, for marks during a sweep
static constexpr uint32_t TEST_HZ_INTERVAL_MS = 200;

void ShakerComponent::set_setting(const char *key, float value) {
  using EngineConfig = ::shaker::Config;
  struct Field {
    const char *name;
    float EngineConfig::*field;
  };
  static const Field FIELDS[] = {
      {"resonance_hz", &EngineConfig::resonance_hz},
      {"hpf_hz", &EngineConfig::hpf_hz},
      {"lpf_hz", &EngineConfig::lpf_hz},
      {"resonance_cut_db", &EngineConfig::resonance_cut_db},
      {"master_gain", &EngineConfig::master_gain},
      {"ceiling", &EngineConfig::ceiling},
      {"peak_release_ms", &EngineConfig::peak_release_ms},
      {"rms_window_s", &EngineConfig::rms_window_s},
      {"rms_threshold_db", &EngineConfig::rms_threshold_db},
      {"rms_attack_s", &EngineConfig::rms_attack_s},
      {"rms_release_s", &EngineConfig::rms_release_s},
  };
  for (const Field &f : FIELDS) {
    if (std::strcmp(f.name, key) == 0) {
      config_.*(f.field) = value;
      return;
    }
  }
  ESP_LOGW(TAG, "Unknown setting %s", key);
}

// RREF rate per dref: edge and g_nrml drefs as fast as the desktop shaker,
// X-Plane caps them at the sim's frame rate; 0 = the client's default
static int dref_rate(int d) {
  switch (d) {
    case ::shaker::ONGROUND_ANY:
    case ::shaker::NOSE_ON_GROUND:
    case ::shaker::LG_THUMPING_0:
    case ::shaker::LG_THUMPING_1:
    case ::shaker::LG_THUMPING_2:
    case ::shaker::G_AXIL:
    case ::shaker::G_NRML_DREF:
      return 30;
    case ::shaker::VS_FPM:
      return 20;
    default:
      return 0;
  }
}

void ShakerComponent::register_drefs() {
  auto *client = this->parent_;
  for (int d = 0; d < ::shaker::DREF_COUNT; d++) {
    // "name[i]" → name, index i
    std::string name = ::shaker::DREF_NAMES[d];
    int index = -1;
    size_t bracket = name.find('[');
    if (bracket != std::string::npos) {
      index = std::stoi(name.substr(bracket + 1));
      name = name.substr(0, bracket);
    }
    client->register_numeric_listener(name, index, [this, d](float value) {
      this->pending_[d] = value;
      this->pending_set_[d] = true;
      this->any_pending_ = true;
    }, dref_rate(d));
  }
  // The client's connect/disconnect triggers: with udp: true, data starting
  // and stopping. Each trigger drives one automation, so the YAML must not
  // set on_websocket_connect / on_websocket_disconnect as well
  auto *on = new Automation<>(client->get_websocket_connect_trigger());
  on->add_action(new LambdaAction<>([this]() {
    this->online_ = true;
    this->online_changed_ = true;
  }));
  auto *off = new Automation<>(client->get_websocket_disconnect_trigger());
  off->add_action(new LambdaAction<>([this]() {
    this->online_ = false;
    this->online_changed_ = true;
  }));
}

void ShakerNumber::control(float value) { this->parent_->apply_number(this, value); }

void ShakerQuietSelect::control(size_t index) { this->parent_->apply_quiet(index); }

void ShakerSoloSelect::control(size_t index) { this->parent_->apply_solo(index); }

void ShakerTestSelect::control(size_t index) { this->parent_->apply_test(index); }

void ShakerComponent::set_value_(ShakerNumber *n, float value) {
  int what = n->what();
  if (what == ShakerNumber::TEST_TONE_HZ) {
    test_tone_hz_ = value;
  } else if (what == ShakerNumber::TEST_SWEEP_S) {
    test_sweep_s_ = value;
  } else if (what == ShakerNumber::SETTING) {
    // Only settings in the YAML have a number, so the key is always present
    if (engine_)
      engine_->set_setting(n->effect(), n->key(), value);
    else
      config_.update(n->effect(), n->key(), value);
  } else if (what == ShakerNumber::MASTER) {
    if (engine_)
      engine_->set_master_gain(value);
    config_.master_gain = value;
  } else if (what == ShakerNumber::RESONANCE) {
    if (engine_)
      engine_->set_resonance(value);
    config_.resonance_hz = value;
  } else if (what == ShakerNumber::RESONANCE_CUT) {
    if (engine_)
      engine_->set_resonance_cut(value);
    config_.resonance_cut_db = value;
  } else if (what >= 0 && what < ::shaker::EFFECT_COUNT) {
    if (engine_)
      engine_->set_gain(what, value);
    config_.gain[what] = value;
  }
}

float ShakerComponent::get_value_(ShakerNumber *n) const {
  const ::shaker::Config &c = engine_ ? engine_->config() : config_;
  int what = n->what();
  if (what == ShakerNumber::TEST_TONE_HZ)
    return test_tone_hz_;
  if (what == ShakerNumber::TEST_SWEEP_S)
    return test_sweep_s_;
  if (what == ShakerNumber::SETTING)
    return c.get(n->effect(), n->key(), 0.0f);
  if (what == ShakerNumber::MASTER)
    return c.master_gain;
  if (what == ShakerNumber::RESONANCE)
    return c.resonance_hz;
  if (what == ShakerNumber::RESONANCE_CUT)
    return c.resonance_cut_db;
  return c.gain[what];
}

void ShakerComponent::apply_number(ShakerNumber *n, float value) {
  ESP_LOGI(TAG, "%s: %g -> %g", n->get_name().c_str(), this->get_value_(n), value);
  this->set_value_(n, value);
  if (!n->live_only())
    n->save(value);
  n->publish_state(value);
}

void ShakerComponent::apply_quiet(size_t index) {
  if (index > ::shaker::QUIET_AUTO)
    return;
  ESP_LOGI(TAG, "Quiet: %s -> %s", QUIET_NAMES[quiet_], QUIET_NAMES[index]);
  quiet_ = (::shaker::QuietMode) index;
  if (sim_) {
    sim_->set_quiet_mode(quiet_);
    online_changed_ = true;  // republish params on the next loop()
  }
  if (quiet_select_ != nullptr) {
    quiet_select_->save((uint32_t) index);
    quiet_select_->publish_state(index);
  }
}

void ShakerComponent::apply_solo(size_t index) {
  // Option 0 is "none", then the effects in index order
  int effect = (int) index - 1;
  if (effect >= ::shaker::EFFECT_COUNT)
    return;
  ESP_LOGI(TAG, "Solo: %s", effect < 0 ? "none" : ::shaker::EFFECT_NAMES[effect]);
  if (engine_)
    engine_->set_solo(effect);
  if (solo_select_ != nullptr)
    solo_select_->publish_state(index);
}

void ShakerComponent::apply_test(size_t index) {
  if (index >= ::shaker::TEST_COUNT || !engine_)
    return;
  ESP_LOGI(TAG, "Test: %s", ::shaker::TEST_NAMES[index]);
  engine_->set_test((int) index, test_tone_hz_, test_sweep_s_);
  test_shown_ = (int) index;
  test_hz_ms_ = 0;
  if (test_select_ != nullptr)
    test_select_->publish_state(index);
}

void ShakerComponent::setup() {
  test_tone_hz_ = config_.resonance_hz;
  // Values changed from --remote override the YAML
  for (auto *n : numbers_) {
    float value;
    if (!n->live_only() && n->restore(value))
      this->set_value_(n, value);
  }
  if (quiet_select_ != nullptr) {
    uint32_t index;
    if (quiet_select_->restore(index) && index <= ::shaker::QUIET_AUTO)
      quiet_ = (::shaker::QuietMode) index;
  }

  engine_.reset(new ::shaker::Engine(config_, (float) sample_rate_));
  sim_.reset(new ::shaker::Sim(engine_->config()));
  sim_->set_quiet_mode(quiet_);
  engine_->set_muted(true);
  for (auto *n : numbers_)
    n->publish_state(this->get_value_(n));
  if (quiet_select_ != nullptr)
    quiet_select_->publish_state((size_t) quiet_);
  if (solo_select_ != nullptr)
    solo_select_->publish_state((size_t) 0);
  if (test_select_ != nullptr)
    test_select_->publish_state((size_t) ::shaker::TEST_OFF);

  i2s_chan_config_t chan_cfg = I2S_CHANNEL_DEFAULT_CONFIG(I2S_NUM_0, I2S_ROLE_MASTER);
  // Small DMA buffers: one block each, so latency stays a few blocks
  chan_cfg.dma_desc_num = 4;
  chan_cfg.dma_frame_num = config_.blocksize;
  chan_cfg.auto_clear = true;
  if (i2s_new_channel(&chan_cfg, &tx_, nullptr) != ESP_OK) {
    ESP_LOGE(TAG, "I2S channel allocation failed");
    this->mark_failed();
    return;
  }
  i2s_std_config_t std_cfg{};
  std_cfg.clk_cfg = I2S_STD_CLK_DEFAULT_CONFIG((uint32_t) sample_rate_);
  std_cfg.slot_cfg = I2S_STD_PHILIPS_SLOT_DEFAULT_CONFIG(I2S_DATA_BIT_WIDTH_16BIT, I2S_SLOT_MODE_STEREO);
  std_cfg.gpio_cfg.mclk = I2S_GPIO_UNUSED;  // PCM5102A makes its own clock from BCK
  std_cfg.gpio_cfg.bclk = (gpio_num_t) bclk_;
  std_cfg.gpio_cfg.ws = (gpio_num_t) lrclk_;
  std_cfg.gpio_cfg.dout = (gpio_num_t) dout_;
  std_cfg.gpio_cfg.din = I2S_GPIO_UNUSED;
  if (i2s_channel_init_std_mode(tx_, &std_cfg) != ESP_OK || i2s_channel_enable(tx_) != ESP_OK) {
    ESP_LOGE(TAG, "I2S setup failed");
    this->mark_failed();
    return;
  }
  if (xTaskCreatePinnedToCore(audio_task_, "shaker_audio", AUDIO_STACK, this, AUDIO_PRIORITY, &task_,
                              core_) != pdPASS) {
    ESP_LOGE(TAG, "Audio task creation failed");
    this->mark_failed();
    return;
  }
  this->set_interval("status", STATUS_INTERVAL_MS, [this]() { this->publish_status_(); });
}

void ShakerComponent::audio_task_(void *arg) {
  auto *self = static_cast<ShakerComponent *>(arg);
  const int n = self->config_.blocksize;
  std::vector<float> out(n);
  std::vector<int16_t> frames(2 * n);
  for (;;) {
    int64_t t0 = esp_timer_get_time();
    self->engine_->render(out.data(), n);
    uint32_t us = (uint32_t) (esp_timer_get_time() - t0);
    self->render_us_sum_.fetch_add(us, std::memory_order_relaxed);
    self->blocks_.fetch_add(1, std::memory_order_relaxed);
    if (us > self->render_us_max_.load(std::memory_order_relaxed))
      self->render_us_max_.store(us, std::memory_order_relaxed);
    // Same signal on both channels; the amp takes one
    for (int i = 0; i < n; i++) {
      float x = out[i] < -1.0f ? -1.0f : out[i] > 1.0f ? 1.0f : out[i];
      int16_t s = (int16_t) lrintf(x * 32767.0f);
      frames[2 * i] = s;
      frames[2 * i + 1] = s;
    }
    size_t written = 0;
    // Blocks on DMA space, so the I2S clock paces this loop
    i2s_channel_write(self->tx_, frames.data(), frames.size() * sizeof(int16_t), &written, portMAX_DELAY);
  }
}

void ShakerComponent::loop() {
  if (!sim_)
    return;
  int test = engine_->test();
#ifdef USE_API
  // A calibration signal needs someone listening: stop it when the panel goes
  if (test != ::shaker::TEST_OFF && !api::global_api_server->is_connected()) {
    this->apply_test(::shaker::TEST_OFF);
    test = ::shaker::TEST_OFF;
  }
#endif
  // A sweep ends by itself
  if (test != test_shown_) {
    test_shown_ = test;
    if (test_select_ != nullptr)
      test_select_->publish_state((size_t) test);
  }
  if ((test == ::shaker::TEST_TONE || test == ::shaker::TEST_SWEEP) && test_hz_sensor_ != nullptr &&
      millis() - test_hz_ms_ >= TEST_HZ_INTERVAL_MS) {
    test_hz_ms_ = millis();
    test_hz_sensor_->publish_state(engine_->test_hz());
  }
  bool changed = false;
  if (online_changed_) {
    online_changed_ = false;
    sim_->set_online(online_);
    changed = true;
  }
  if (any_pending_) {
    any_pending_ = false;
    sim_->begin();
    for (int d = 0; d < ::shaker::DREF_COUNT; d++) {
      if (pending_set_[d]) {
        pending_set_[d] = false;
        sim_->set(d, pending_[d]);
      }
    }
    int n = sim_->end(millis() / 1000.0);
    for (int i = 0; i < n; i++) {
      const ::shaker::ThumpOut &ev = sim_->events()[i];
      engine_->push_thump(ev.amp, ev.hz, ev.tau_s, ev.effect);
    }
    changed = true;
  }
  if (changed) {
    ::shaker::Params p;
    sim_->snapshot(p);
    engine_->set_params(p);
    engine_->set_muted(sim_->mute_reasons() != 0);
  }
}

void ShakerComponent::publish_status_() {
  uint32_t blocks = blocks_.exchange(0);
  uint32_t sum = render_us_sum_.exchange(0);
  uint32_t max = render_us_max_.exchange(0);
  float block_us = 1e6f * (float) config_.blocksize / (float) sample_rate_;
  float load = 100.0f * (float) max / block_us;
  float rms = engine_->out_rms();
  float level = rms > 1e-6f ? 20.0f * log10f(rms) : -120.0f;

  // "live" or "muted: offline, paused", then "; quiet" while the engines are quiet
  std::string status;
  int reasons = sim_->mute_reasons();
  if (reasons == 0) {
    status = "live";
  } else {
    static const char *const NAMES[] = {"offline", "paused", "replay", "crashed"};
    status = "muted: ";
    bool first = true;
    for (int i = 0; i < 4; i++) {
      if (reasons & (1 << i)) {
        status += first ? "" : ", ";
        status += NAMES[i];
        first = false;
      }
    }
  }
  if (sim_->quiet())
    status += "; quiet";

  if (status_ != nullptr && status_->get_state() != status)
    status_->publish_state(status);
  if (level_ != nullptr)
    level_->publish_state(level);
  if (gain_reduction_ != nullptr)
    gain_reduction_->publish_state(engine_->gain_reduction_db());
  if (clips_ != nullptr)
    clips_->publish_state((float) engine_->clips());
  if (load_ != nullptr)
    load_->publish_state(load);

  load_max_pct_ = std::max(load_max_pct_, load);
  if (++status_ticks_ >= LOG_TICKS) {
    status_ticks_ = 0;
    ESP_LOGI(TAG, "%s  out %.1f dBFS  GR %.1f dB  clips %ld  render avg %u us, max %.0f%% of %.0f us",
             status.c_str(), level, engine_->gain_reduction_db(), engine_->clips(),
             blocks ? (unsigned) (sum / blocks) : 0u, load_max_pct_, block_us);
    load_max_pct_ = 0;
  }
}

void ShakerComponent::dump_config() {
  ESP_LOGCONFIG(TAG, "Shaker:");
  ESP_LOGCONFIG(TAG, "  I2S BCLK %d, LRCLK %d, DOUT %d", bclk_, lrclk_, dout_);
  ESP_LOGCONFIG(TAG, "  %d Hz, block %d, audio on core %d", sample_rate_, config_.blocksize, core_);
  // Live values (YAML, or flash if changed from --remote) at INFO, so they
  // show without a DEBUG logger
  ESP_LOGI(TAG, "Quiet %s", QUIET_NAMES[quiet_]);
  for (auto *n : numbers_)
    ESP_LOGI(TAG, "%s: %g%s", n->get_name().c_str(), this->get_value_(n), n->stored() ? " (stored)" : "");
}

}  // namespace shaker_device
}  // namespace esphome
