#pragma once
// Dataref values → named params, edge events (thumps) and mute state: the
// Dataref values → named params, edge events and mute state. Runs on the network side.

#include "config.h"
#include "params.h"

namespace shaker {

// Datarefs the params read; arrays are one entry per element
enum Dref : int {
  PAUSED,
  IN_REPLAY,
  CRASHED,
  AP_PHASE,
  GROUNDSPEED,
  IAS,
  ONGROUND_ANY,
  NOSE_ON_GROUND,
  VS_FPM,
  MLG_ROLL,
  LG_THUMPING_0,
  LG_THUMPING_1,
  LG_THUMPING_2,
  N1_ARRAY_0,
  N1_ARRAY_1,
  SPOOL_UP_0,
  SPOOL_UP_1,
  START_T3_0,
  START_T3_1,
  START_COMB_T3_0,
  START_COMB_T3_1,
  FUEL_CO_0,
  FUEL_CO_1,
  ENG_N2_0,
  ENG_N2_1,
  REV_DEPLOY_0,
  REV_DEPLOY_1,
  ENG_REV_0,
  ENG_REV_1,
  G_AXIL,
  APU_SPEED,
  PTU_SOUND,
  PTU_VOLUME,
  TOT_LEFT_BRAKE,
  TOT_RIGHT_BRAKE,
  SIM_PARKBRAKE,
  PARK_BRAKE_FLAG,
  BRAKE_FAN_VOLUME,
  SKID_0,
  SKID_1,
  SKID_2,
  G_NRML_DREF,
  WAKE_EFFECT,
  SPOILER_POS_4,
  STALL_RATIO,
  LG_EXT_RET,
  LG_RATTLE,
  FLAP_RATE,
  SLAT_RATE,
  NOSE_GEAR_IND,
  LEFT_GEAR_IND,
  RIGHT_GEAR_IND,
  SPOILER_1,
  SPOILER_6,
  WIND_VOL,
  FLAP_RATIO,
  FLAP_LEVER,
  ROLL_RATE,
  DREF_COUNT,
};

// "name" or "name[idx]", as the CSV captures and RREF keys name them
extern const char *const DREF_NAMES[DREF_COUNT];

// Dref index by name, -1 if unknown
int dref_index(const char *name);

enum QuietMode : int { QUIET_OFF, QUIET_ON, QUIET_AUTO };

enum MuteReason : int {
  MUTE_OFFLINE = 1,
  MUTE_PAUSED = 2,
  MUTE_REPLAY = 4,
  MUTE_CRASHED = 8,
};

struct ThumpOut {
  float amp;
  // 0: the resonance
  float hz;
  float tau_s;
  int effect;
};

class Sim {
 public:
  // Gains and settings are read live from config
  explicit Sim(const Config &config) : config_(config) {}

  void set_online(bool online) { online_ = online; }
  bool online() const { return online_; }
  void set_quiet_mode(QuietMode m) { quiet_mode_ = m; }
  QuietMode quiet_mode() const { return quiet_mode_; }

  // One update: begin, set each changed value, end at time t (s); end
  // returns the number of thumps in events()
  void begin();
  void set(int dref, float value);
  int end(double t);
  const ThumpOut *events() const { return events_; }

  void snapshot(Params &p) const;
  // MuteReason bits, 0 = live
  int mute_reasons() const;
  bool quiet() const;

  float value(int dref) const { return val_[dref]; }
  bool has(int dref) const { return has_[dref]; }

  static constexpr int MAX_EVENTS = 16;

 private:
  float v(int d, float def = 0.0f) const { return has_[d] ? val_[d] : def; }
  float n(int d) const;
  bool on_ground() const { return v(ONGROUND_ANY) > 0.5f; }
  bool changed_with_prev(int d) const { return changed_[d] && prev_has_[d]; }
  bool rose(int d, float above) const;
  bool fell(int d, float below) const;
  bool merged(int kind);
  float gain(int effect) const { return config_.gain[effect]; }
  float setting(int effect, const char *key, float def) const {
    return config_.get(effect, key, def);
  }
  void thump(int effect, float amp, float tau_s, float hz = 0.0f);
  void touchdown(double t);
  void joints(double dt);
  void clunks();
  void heave_arm(double dt);
  float brake(bool ground) const;

  const Config &config_;
  float val_[DREF_COUNT] = {};
  bool has_[DREF_COUNT] = {};
  float prev_val_[DREF_COUNT] = {};
  bool prev_has_[DREF_COUNT] = {};
  bool changed_[DREF_COUNT] = {};
  bool online_ = false;
  QuietMode quiet_mode_ = QUIET_OFF;
  double t_ = 0;

  // Touchdown state
  bool airborne_ = false, mains_down_ = false;
  double airborne_since_ = 0;
  float latched_fpm_ = 0;
  // Strongest main touchdown of the current landing, bounces included
  float landing_amp_ = 0;
  // Last time each merged clunk kind fired: reverse, gear, spoilers
  double last_clunk_[3] = {-1e9, -1e9, -1e9};
  // Distance rolled since the last runway joint, m
  double joint_dist_ = 0;
  // Last time onground_any changed, for the airframe shake hold
  bool ground_changed_ = false;
  double ground_changed_at_ = 0;
  // Last landing touchdown, so the rollout isn't taken for a takeoff roll
  double touchdown_at_ = -1e9;
  // Heave armed until these times: flap or slat extension, rotation, roll
  double flap_until_ = -1e9, rotate_until_ = -1e9, roll_until_ = -1e9;
  // Bank change of the current roll in one direction, deg
  double rolled_ = 0;

  ThumpOut events_[MAX_EVENTS];
  int n_events_ = 0;
};

}  // namespace shaker
