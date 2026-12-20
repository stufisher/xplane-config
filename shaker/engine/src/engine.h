#pragma once
// Audio engine: effects, thump voices, buses, output chain and fades.
//
// One writer (network side) calls set_params / push_thump / set_muted; one
// reader (audio side) calls render. Params pass through a seqlock and
// thumps through a single-producer ring, so render takes no locks.

#include <atomic>
#include <memory>
#include <vector>

#include "config.h"
#include "dsp.h"
#include "effects.h"
#include "params.h"
#include "voices.h"

namespace shaker {

// Calibration signals. Tone and sweep play at the ceiling with the limiters
// bypassed; thump is a touchdown thump every 2 s through the limiters. All
// play through a sim mute, with the effects off
enum TestMode : int { TEST_OFF, TEST_TONE, TEST_SWEEP, TEST_THUMP, TEST_COUNT };
extern const char *const TEST_NAMES[TEST_COUNT];
int test_index(const char *name);

class Engine {
 public:
  Engine(const Config &config, float fs);

  // Network side
  void set_params(const Params &p);
  // A thump at amp (gain applied), hz (0: the resonance) and decay tau;
  // effect for status, -1 none
  void push_thump(float amp, float hz, float tau_s, int effect = -1);
  void set_muted(bool m) { muted_.store(m); }
  void set_stopping(bool s) { stopping_.store(s); }
  // Play one effect alone (its continuous sound and its thumps); -1 all
  void set_solo(int effect) { solo_.store(effect); }
  int solo() const { return solo_.load(); }
  // Start a calibration signal, or stop with TEST_OFF. hz: the tone's
  // frequency (0: the resonance); duration_s: the sweep's length
  void set_test(int mode, float hz = 0.0f, float duration_s = 30.0f);
  // The signal playing (a finished sweep reads TEST_OFF), and its frequency
  int test() const;
  float test_hz() const;

  // Live tuning
  void set_gain(int effect, float gain) { config_.gain[effect] = gain; }
  void set_master_gain(float gain) { config_.master_gain = gain; }
  void set_resonance(float hz);
  void set_resonance_cut(float db);
  // An effect setting from the config; the effect re-reads its settings
  // on the audio side before the next block. False if not in the config
  bool set_setting(int effect, const char *key, float value);
  const Config &config() const { return config_; }

  // Audio side
  void render(float *out, int n);

  // Status
  float fs() const { return fs_; }
  float out_rms() const { return out_rms_; }
  float fade() const { return fade_; }
  bool silent() const { return fade_ == 0.0f; }
  long clips() const { return clips_; }
  float gain_reduction_db() const;
  // Thumps played so far, and the last one's effect and amplitude
  long thumps_played() const { return thumps_played_; }
  int last_thump_effect() const { return last_thump_effect_; }
  float last_thump_amp() const { return last_thump_amp_; }
  // Continuous effects audible in the last block, one bit per effect index
  uint32_t sounding() const { return sounding_.load(); }
  // Continuous sounds started so far, and the last one's effect
  long sounds_started() const { return sounds_started_; }
  int last_sound_effect() const { return last_sound_effect_; }

  static constexpr int MAX_BLOCK = 1024;
  static constexpr int QUEUE = 32;
  static constexpr float START_FADE_S = 0.5f;
  static constexpr float MUTE_FADE_S = 0.2f;
  static constexpr float SWEEP_F0_HZ = 15.0f;
  static constexpr float SWEEP_F1_HZ = 120.0f;
  static constexpr float TEST_THUMP_TAU_S = 0.12f;
  static constexpr float TEST_THUMP_PERIOD_S = 2.0f;
  static constexpr float TEST_THUMP_DELAY_S = 0.5f;

 private:
  struct ThumpEvent {
    float amp, hz, tau_s;
    int effect;
  };

  void render_block(float *out, int n);
  // The calibration signal into the buses; returns the mode playing
  int render_test(float *thump, float *cont, int n);
  void read_params();
  void handle_events(bool silenced, int solo);
  void chain(float *x, int n, bool bypass);

  Config config_;
  float fs_;
  std::vector<std::unique_ptr<EffectBase>> effects_;
  ThumpPool thumps_;
  Params params_;

  // Seqlock: odd while the writer copies
  Params pending_;
  std::atomic<unsigned> seq_{0};
  unsigned seen_ = 0;

  ThumpEvent queue_[QUEUE];
  std::atomic<unsigned> head_{0}, tail_{0};

  std::atomic<bool> muted_{false}, stopping_{false};
  std::atomic<int> solo_{-1};

  // Test request (network side): fields, then the sequence number;
  // test_req_hz_ is the starting frequency
  std::atomic<int> test_req_{TEST_OFF};
  std::atomic<float> test_req_hz_{0}, test_req_s_{30};
  std::atomic<unsigned> test_seq_{0};
  // Audio side; test_mode_, test_hz_ and test_seen_ also read by test()
  std::atomic<int> test_mode_{TEST_OFF};
  std::atomic<float> test_hz_{0};
  std::atomic<unsigned> test_seen_{0};
  float test_level_ = 0, test_phase_ = 0, test_t_s_ = 0, test_dur_s_ = 30;
  int test_countdown_ = 0;
  // Effects to reconfigure, one bit per effect index
  std::atomic<uint32_t> reconfigure_{0};

  Biquad hpf_, lpf1_, lpf2_, resonance_cut_;
  RmsLimiter rms_;
  PeakLimiter peak_;

  std::vector<float> thump_buf_, cont_buf_, fx_buf_;
  std::atomic<uint32_t> sounding_{0};
  long sounds_started_ = 0;
  int last_sound_effect_ = -1;
  float fade_ = 0, out_rms_ = 0;
  long clips_ = 0, thumps_played_ = 0;
  int last_thump_effect_ = -1;
  float last_thump_amp_ = 0;
};

}  // namespace shaker
