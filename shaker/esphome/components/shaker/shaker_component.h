#pragma once
// Bass shaker: datarefs from xplane_client → Sim (params, thumps, mute) in
// the loop task; Engine renders on its own task into an I2S DAC.

#include <atomic>
#include <memory>
#include <vector>

#include <driver/i2s_std.h>
#include <freertos/FreeRTOS.h>
#include <freertos/task.h>

#include "esphome/components/number/number.h"
#include "esphome/components/select/select.h"
#include "esphome/components/sensor/sensor.h"
#include "esphome/components/text_sensor/text_sensor.h"
#include "esphome/components/xplane_client/xplane_client.h"
#include "esphome/core/component.h"
#include "esphome/core/helpers.h"
#include "esphome/core/preferences.h"

#include "config.h"
#include "engine.h"
#include "sim.h"

namespace esphome {
namespace shaker_device {

class ShakerComponent;

// A gain (effect index), master gain, resonance, its cut or effect setting; applied
// live and kept in flash, so it overrides the YAML value after the first change
class ShakerNumber : public number::Number, public Parented<ShakerComponent> {
 public:
  static constexpr int MASTER = -1;
  static constexpr int RESONANCE = -2;
  static constexpr int SETTING = -3;
  // The next test tone's frequency and sweep's length: live only, not kept in flash
  static constexpr int TEST_TONE_HZ = -4;
  static constexpr int TEST_SWEEP_S = -5;
  static constexpr int RESONANCE_CUT = -6;
  bool live_only() const { return what_ == TEST_TONE_HZ || what_ == TEST_SWEEP_S; }

  void set_what(int what) { what_ = what; }
  int what() const { return what_; }
  void set_setting(int effect, const char *key) {
    effect_ = effect;
    key_ = key;
  }
  int effect() const { return effect_; }
  const char *key() const { return key_; }
  // The stored value, if any
  bool restore(float &value) {
    pref_ = this->make_entity_preference<float>();
    stored_ = pref_.load(&value);
    return stored_;
  }
  // Value came from flash at boot, overriding the YAML
  bool stored() const { return stored_; }
  void save(float value) { pref_.save(&value); }

 protected:
  void control(float value) override;
  int what_{MASTER};
  // SETTING only
  int effect_{-1};
  const char *key_{""};
  bool stored_{false};
  ESPPreferenceObject pref_;
};

// Quiet off / on / auto, kept in flash
class ShakerQuietSelect : public select::Select, public Parented<ShakerComponent> {
 public:
  bool restore(uint32_t &index) {
    pref_ = this->make_entity_preference<uint32_t>();
    return pref_.load(&index);
  }
  void save(uint32_t index) { pref_.save(&index); }

 protected:
  void control(size_t index) override;
  ESPPreferenceObject pref_;
};

// One effect alone, or "none"; not kept in flash
class ShakerSoloSelect : public select::Select, public Parented<ShakerComponent> {
 protected:
  void control(size_t index) override;
};

// Calibration signal: off / tone / sweep / thump (Engine's TestMode order);
// not kept in flash
class ShakerTestSelect : public select::Select, public Parented<ShakerComponent> {
 protected:
  void control(size_t index) override;
};

class ShakerComponent : public Component, public Parented<xplane_client::XPlaneClient> {
 public:
  void set_pins(int bclk, int lrclk, int dout) {
    bclk_ = bclk;
    lrclk_ = lrclk;
    dout_ = dout;
  }
  void set_audio(int sample_rate, int blocksize, int core) {
    sample_rate_ = sample_rate;
    config_.blocksize = blocksize;
    core_ = core;
  }
  void set_quiet(int mode) { quiet_ = (::shaker::QuietMode) mode; }
  // A top-level or limiter setting by config.yaml name
  void set_setting(const char *key, float value);
  void set_effect(const char *effect, const char *key, float value) { config_.set(effect, key, value); }
  // One numeric listener per Sim dataref, plus online/offline from the
  // client's connect triggers
  void register_drefs();

  // Entities for --remote
  void add_number(ShakerNumber *n) { numbers_.push_back(n); }
  void set_quiet_select(ShakerQuietSelect *s) { quiet_select_ = s; }
  void set_solo_select(ShakerSoloSelect *s) { solo_select_ = s; }
  void set_test_select(ShakerTestSelect *s) { test_select_ = s; }
  void set_status_sensors(text_sensor::TextSensor *status, sensor::Sensor *level, sensor::Sensor *gain_reduction,
                          sensor::Sensor *clips, sensor::Sensor *load) {
    status_ = status;
    level_ = level;
    gain_reduction_ = gain_reduction;
    clips_ = clips;
    load_ = load;
  }
  void set_test_hz_sensor(sensor::Sensor *s) { test_hz_sensor_ = s; }
  // From the entities: apply live, store, publish
  void apply_number(ShakerNumber *n, float value);
  void apply_quiet(size_t index);
  void apply_solo(size_t index);
  void apply_test(size_t index);

  void setup() override;
  void loop() override;
  void dump_config() override;
  float get_setup_priority() const override { return setup_priority::AFTER_WIFI; }

 protected:
  static void audio_task_(void *arg);
  // Live value into the engine config (before or after the engine exists)
  void set_value_(ShakerNumber *n, float value);
  float get_value_(ShakerNumber *n) const;
  void publish_status_();

  ::shaker::Config config_;
  std::unique_ptr<::shaker::Engine> engine_;
  std::unique_ptr<::shaker::Sim> sim_;
  ::shaker::QuietMode quiet_{::shaker::QUIET_AUTO};

  int bclk_{-1}, lrclk_{-1}, dout_{-1};
  int sample_rate_{16000};
  int core_{1};
  i2s_chan_handle_t tx_{nullptr};
  TaskHandle_t task_{nullptr};

  // Values from the listeners, applied to the Sim once per loop()
  float pending_[::shaker::DREF_COUNT] = {};
  bool pending_set_[::shaker::DREF_COUNT] = {};
  bool any_pending_{false};
  bool online_{false}, online_changed_{false};

  std::vector<ShakerNumber *> numbers_;
  ShakerQuietSelect *quiet_select_{nullptr};
  ShakerSoloSelect *solo_select_{nullptr};
  ShakerTestSelect *test_select_{nullptr};

  // Calibration: what the next tone / sweep plays, the mode last published,
  // and the playing frequency's sensor
  float test_tone_hz_{0}, test_sweep_s_{30};
  int test_shown_{::shaker::TEST_OFF};
  sensor::Sensor *test_hz_sensor_{nullptr};
  uint32_t test_hz_ms_{0};
  text_sensor::TextSensor *status_{nullptr};
  sensor::Sensor *level_{nullptr}, *gain_reduction_{nullptr}, *clips_{nullptr}, *load_{nullptr};
  uint32_t status_ticks_{0};
  float load_max_pct_{0};

  // Audio task timing, us per block
  std::atomic<uint32_t> render_us_max_{0};
  std::atomic<uint32_t> render_us_sum_{0};
  std::atomic<uint32_t> blocks_{0};
};

}  // namespace shaker_device
}  // namespace esphome
