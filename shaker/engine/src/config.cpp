#include "config.h"
#include "params.h"

#include <cstring>

namespace shaker {

const char *const EFFECT_NAMES[EFFECT_COUNT] = {
    "ground_roll", "joints",       "touchdown",    "engines",    "takeoff_shove",
    "reverse",     "engine_start", "apu",          "ptu",        "brakes",
    "park_brake",  "brake_fan",    "turbulence",   "wake",       "speedbrake",
    "stall",       "gear_transit", "gear_lock",    "gear_rattle", "flap_motor",
    "ground_spoilers", "airflow", "flap_buffet",
    "airframe", "heave",
};

const char *const PARAM_NAMES[PARAM_COUNT] = {
    "gs_kt",   "ias_kt",       "on_ground",  "quiet",     "roll",
    "n1_0",    "n1_1",         "rev_0",      "rev_1",     "spool_0",    "spool_1",
    "starter_0", "starter_1",  "comb_0",     "comb_1",    "n2_0",       "n2_1",
    "accel_g", "apu",          "ptu",        "brake",     "brake_fan",  "skid",
    "g_nrml",  "wake",         "speedbrake", "stall",     "gear_transit", "gear_rattle",
    "flap_motor", "airflow", "flap_buffet",
    "airframe_gate", "heave_arm",
};

static int index_of(const char *const *names, int count, const char *name) {
  for (int i = 0; i < count; i++)
    if (std::strcmp(names[i], name) == 0) return i;
  return -1;
}

int effect_index(const char *name) { return index_of(EFFECT_NAMES, EFFECT_COUNT, name); }
int param_index(const char *name) { return index_of(PARAM_NAMES, PARAM_COUNT, name); }

void Params::clear() {
  for (float &x : v) x = 0.0f;
  v[G_NRML] = 1.0f;
  v[AIRFRAME_GATE] = 1.0f;
}

bool Config::set(const char *effect, const char *key, float value) {
  int e = effect_index(effect);
  if (e < 0) return false;
  if (std::strcmp(key, "gain") == 0) {
    gain[e] = value;
    return true;
  }
  for (Setting &s : settings_) {
    if (s.effect == e && s.key == key) {
      s.value = value;
      return true;
    }
  }
  settings_.push_back({e, key, value});
  return true;
}

bool Config::update(int effect, const char *key, float value) {
  for (Setting &s : settings_) {
    if (s.effect == effect && s.key == key) {
      s.value = value;
      return true;
    }
  }
  return false;
}

float Config::get(int effect, const char *key, float def) const {
  for (const Setting &s : settings_)
    if (s.effect == effect && s.key == key) return s.value;
  return def;
}

}  // namespace shaker
