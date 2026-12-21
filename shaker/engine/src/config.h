#pragma once
// Engine settings: the C++ side of config.yaml

#include <string>
#include <vector>

namespace shaker {

enum Effect : int {
  GROUND_ROLL,
  JOINTS,
  TOUCHDOWN,
  ENGINES,
  TAKEOFF_SHOVE,
  REVERSE,
  ENGINE_START,
  APU,
  PTU,
  BRAKES,
  PARK_BRAKE,
  BRAKE_FAN,
  TURBULENCE,
  WAKE,
  SPEEDBRAKE,
  STALL,
  GEAR_TRANSIT,
  GEAR_LOCK,
  GEAR_RATTLE,
  FLAP_MOTOR,
  GROUND_SPOILERS,
  AIRFLOW,
  FLAP_BUFFET,
  AIRFRAME,
  HEAVE,
  EFFECT_COUNT,
};

extern const char *const EFFECT_NAMES[EFFECT_COUNT];

// Effect index by config name, -1 if unknown
int effect_index(const char *name);

struct Config {
  float resonance_hz = 22.1f;
  float hpf_hz = 13.0f;
  float lpf_hz = 100.0f;
  float resonance_cut_db = -6.0f;
  float master_gain = 0.7f;
  float ceiling = 0.9f;
  float peak_release_ms = 150.0f;
  float rms_window_s = 3.0f;
  float rms_threshold_db = -6.0f;
  float rms_attack_s = 0.5f;
  float rms_release_s = 3.0f;
  int blocksize = 256;
  // Per effect; 0 disables
  float gain[EFFECT_COUNT] = {};

  // Sets a per-effect setting such as engines.base_hz, or its gain; false
  // if the effect is unknown
  bool set(const char *effect, const char *key, float value);
  // A per-effect setting, or def if not set
  float get(int effect, const char *key, float def) const;
  // Changes a setting already present, never adding one, so readers on
  // another thread see no reallocation; false if it isn't there
  bool update(int effect, const char *key, float value);

 private:
  struct Setting {
    int effect;
    std::string key;
    float value;
  };
  std::vector<Setting> settings_;
};

}  // namespace shaker
