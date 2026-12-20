#include "sim.h"

#include <algorithm>
#include <cmath>
#include <cstring>

#include "dsp.h"

namespace shaker {

#define FMOD "AirbusFBW/fmod"

const char *const DREF_NAMES[DREF_COUNT] = {
    "sim/time/paused",
    "sim/time/is_in_replay",
    "sim/flightmodel2/misc/has_crashed",
    "AirbusFBW/APPhase",
    "sim/flightmodel2/position/groundspeed",
    "sim/flightmodel/position/indicated_airspeed",
    "sim/flightmodel/failures/onground_any",
    "sim/flightmodel2/gear/on_ground[0]",
    "sim/flightmodel/position/vh_ind_fpm",
    FMOD "/env/mlgroll",
    FMOD "/env/lgthumping[0]",
    FMOD "/env/lgthumping[1]",
    FMOD "/env/lgthumping[2]",
    FMOD "/eng/N1Array[0]",
    FMOD "/eng/N1Array[1]",
    FMOD "/eng/SpoolUpArray[0]",
    FMOD "/eng/SpoolUpArray[1]",
    FMOD "/eng/StartT3[0]",
    FMOD "/eng/StartT3[1]",
    FMOD "/eng/StartCombT3[0]",
    FMOD "/eng/StartCombT3[1]",
    FMOD "/eng/FuelCOArray[0]",
    FMOD "/eng/FuelCOArray[1]",
    "AirbusFBW/ENGN2Speed[0]",
    "AirbusFBW/ENGN2Speed[1]",
    "AirbusFBW/EngineReverserDeloymentArray[0]",
    "AirbusFBW/EngineReverserDeloymentArray[1]",
    "AirbusFBW/ENGRevArray[0]",
    "AirbusFBW/ENGRevArray[1]",
    "sim/flightmodel/forces/g_axil",
    "AirbusFBW/APUN",
    FMOD "/sys/ptusound",
    FMOD "/sys/ptuvol",
    "AirbusFBW/TotLeftBrake",
    "AirbusFBW/TotRightBrake",
    "sim/flightmodel/controls/parkbrake",
    "AirbusFBW/ParkBrake",
    FMOD "/sys/brakefanvol",
    "sim/flightmodel2/gear/tire_skid_ratio[0]",
    "sim/flightmodel2/gear/tire_skid_ratio[1]",
    "sim/flightmodel2/gear/tire_skid_ratio[2]",
    "sim/flightmodel/forces/g_nrml",
    "sim/flightmodel/forces/wake_turbulence_effect",
    "AirbusFBW/SpoilerPositionArray[4]",
    "sim/cockpit2/annunciators/stall_warning_ratio",
    FMOD "/sys/lgextret",
    FMOD "/env/lgrattle",
    FMOD "/sys/flaprate",
    FMOD "/sys/slatrate",
    "AirbusFBW/NoseGearInd",
    "AirbusFBW/LeftGearInd",
    "AirbusFBW/RightGearInd",
    "anim/spoiler/1",
    "anim/spoiler/6",
    FMOD "/env/windvol",
    "sim/flightmodel2/controls/flap1_deploy_ratio",
    "AirbusFBW/FlapLeverRatio",
    "sim/flightmodel/position/Prad",
};

int dref_index(const char *name) {
  for (int i = 0; i < DREF_COUNT; i++)
    if (std::strcmp(DREF_NAMES[i], name) == 0) return i;
  return -1;
}

namespace {

constexpr float MS_TO_KT = 1.943844f;
// Airborne for less than this before contact is not a new touchdown
constexpr double BOUNCE_S = 0.3;
// Smallest touchdown thump, as a share of the touchdown gain
constexpr float TOUCHDOWN_FLOOR = 0.15f;
// Airborne longer than this starts a new landing (bounces stay in one)
constexpr double NEW_LANDING_S = 10.0;
// Nose gear thump relative to the landing's main gear one
constexpr float NOSE_RATIO = 0.4f;
// Ground deceleration giving full brake judder, g
constexpr float FULL_BRAKE_DECEL_G = 0.25f;
// Brake input above this counts as braking
constexpr float BRAKING = 0.02f;
// Clunks of one kind closer together than this merge into one
constexpr double GEAR_MERGE_S = 0.3;
// Below this the flap/slat motor counts as stopped
constexpr float MOTOR_STOPPED = 0.01f;
// Engine counts as running above this N2 %
constexpr float RUNNING_N2 = 60.0f;
// FMS phases quiet auto silences the engines in: climb, cruise
constexpr int PHASE_CLIMB = 2, PHASE_CRUISE = 3;
// Flap buffet is full at FULL flap and this IAS (kt), the FULL limit speed
constexpr float FLAP_FULL_IAS = 180.0f;
// Ground spoilers read this when deployed
constexpr float SPOILER_DEPLOYED = 0.8f;
// Ground roll this long after a touchdown is still the landing rollout
constexpr double ROLLOUT_S = 30.0;
// Rolling faster than this, deg/s, continues a roll
constexpr float ROLLING_DPS = 1.5f;
constexpr float RAD_TO_DEG = 57.29578f;

enum Clunk { CLUNK_REVERSE, CLUNK_GEAR, CLUNK_SPOILERS };

// Full-scale value per dataref; 1 if not listed. From captures, except
// assumed 0..1: TotLeft/RightBrake (0.7 with the park brake set),
// tire_skid_ratio, wake_turbulence_effect (reads 1 parked), stall_warning_ratio
float scale_of(int d) {
  switch (d) {
    // % (N1 idle ~20)
    case N1_ARRAY_0:
    case N1_ARRAY_1:
    case APU_SPEED:
      return 100.0f;
    // 0.21 with the fans on at the gate
    case BRAKE_FAN_VOLUME:
      return 0.25f;
    // 0.33 clean at 250 kt, 0.56 gear down at 240 kt, 0.84 with gear doors open
    case WIND_VOL:
      return 0.6f;
    // deg; 25 at full speedbrake
    case SPOILER_POS_4:
      return 25.0f;
    case SPOILER_1:
    case SPOILER_6:
      return SPOILER_DEPLOYED;
    default:
      return 1.0f;
  }
}

}  // namespace

float Sim::n(int d) const { return clamp01(v(d) / scale_of(d)); }

bool Sim::rose(int d, float above) const {
  return changed_with_prev(d) && prev_val_[d] <= above && above < val_[d];
}

bool Sim::fell(int d, float below) const {
  return changed_with_prev(d) && prev_val_[d] > below && below >= val_[d];
}

bool Sim::merged(int kind) {
  if (t_ - last_clunk_[kind] < GEAR_MERGE_S) return false;
  last_clunk_[kind] = t_;
  return true;
}

void Sim::thump(int effect, float amp, float tau_s, float hz) {
  float g = gain(effect);
  if (g > 0 && amp > 0 && n_events_ < MAX_EVENTS) events_[n_events_++] = {g * amp, hz, tau_s, effect};
}

void Sim::begin() {
  std::memcpy(prev_val_, val_, sizeof val_);
  std::memcpy(prev_has_, has_, sizeof has_);
  std::memset(changed_, 0, sizeof changed_);
  n_events_ = 0;
}

void Sim::set(int d, float value) {
  if (d < 0 || d >= DREF_COUNT) return;
  val_[d] = value;
  has_[d] = true;
  changed_[d] = true;
}

int Sim::end(double t) {
  double dt = t_ != 0 ? t - t_ : 0.0;
  t_ = t;
  if (changed_with_prev(ONGROUND_ANY) && (prev_val_[ONGROUND_ANY] > 0.5f) != on_ground()) {
    ground_changed_ = true;
    ground_changed_at_ = t;
  }
  touchdown(t);
  joints(dt);
  clunks();
  heave_arm(dt);
  return n_events_;
}

void Sim::touchdown(double t) {
  bool any_now = on_ground();
  if (!any_now) {
    if (!airborne_) {
      airborne_ = true;
      airborne_since_ = t;
    }
    if (changed_[VS_FPM]) latched_fpm_ = v(VS_FPM);
    mains_down_ = false;
  }
  if (changed_with_prev(ONGROUND_ANY)) {
    bool was = prev_val_[ONGROUND_ANY] > 0.5f;
    if (any_now && !was) {
      double airborne_s = airborne_ ? t - airborne_since_ : 0.0;
      if (airborne_s >= BOUNCE_S) {
        float full = setting(TOUCHDOWN, "fpm_full_scale", 600.0f);
        float amp = std::max(TOUCHDOWN_FLOOR, clamp01(-latched_fpm_ / full));
        thump(TOUCHDOWN, amp, 0.12f);
        mains_down_ = true;
        touchdown_at_ = t;
        // The touchdown spike isn't a balloon or a turn
        flap_until_ = roll_until_ = -1e9;
        if (airborne_s >= NEW_LANDING_S) landing_amp_ = 0;
        landing_amp_ = std::max(landing_amp_, amp);
      }
      airborne_ = false;
    }
  }
  // Nose wheel down after the mains; scaled from the landing's firmest main
  // touchdown, as a bounce leaves the latched rate near zero
  if (rose(NOSE_ON_GROUND, 0.5f) && mains_down_) {
    thump(TOUCHDOWN, std::max(TOUCHDOWN_FLOOR, landing_amp_) * NOSE_RATIO, 0.08f, 30.0f);
  }
}

void Sim::joints(double dt) {
  if (setting(JOINTS, "source_distance", 0.0f) > 0.5f) {
    if (!on_ground() || dt <= 0) return;
    float gs = v(GROUNDSPEED);
    if (gs * MS_TO_KT < 3) return;
    joint_dist_ += gs * dt;
    double spacing = setting(JOINTS, "joint_spacing_m", 20.0f);
    if (joint_dist_ >= spacing) {
      joint_dist_ = std::fmod(joint_dist_, spacing);
      thump(JOINTS, 0.3f + 0.7f * clamp01(gs * MS_TO_KT / 120), 0.05f, 35.0f);
    }
    return;
  }
  for (int d = LG_THUMPING_0; d <= LG_THUMPING_2; d++) {
    // sqrt so taxi-speed pulses (0.2) are still felt
    if (changed_with_prev(d) && val_[d] > 0 && prev_val_[d] <= 0)
      thump(JOINTS, std::sqrt(n(d)), 0.05f, 35.0f);
  }
}

void Sim::clunks() {
  // Reverser unlock (leaving 0) and stow (back to 0); both engines give one
  for (int d = ENG_REV_0; d <= ENG_REV_1; d++) {
    if (changed_with_prev(d) && (prev_val_[d] == 0) != (val_[d] == 0) && merged(CLUNK_REVERSE))
      thump(REVERSE, setting(REVERSE, "clunk", 0.6f), 0.06f);
  }
  // Park brake set / release
  if (changed_with_prev(PARK_BRAKE_FLAG) && val_[PARK_BRAKE_FLAG] != prev_val_[PARK_BRAKE_FLAG])
    thump(PARK_BRAKE, 1.0f, 0.06f);
  // Gear up-lock (0) or down-lock (2), and unlock on leaving either
  bool locked = false, unlocked = false;
  for (int d = NOSE_GEAR_IND; d <= RIGHT_GEAR_IND; d++) {
    if (!changed_with_prev(d) || prev_val_[d] == val_[d]) continue;
    if (val_[d] == 0 || val_[d] == 2) locked = true;
    if (prev_val_[d] == 0 || prev_val_[d] == 2) unlocked = true;
  }
  if (locked) {
    if (merged(CLUNK_GEAR)) thump(GEAR_LOCK, 1.0f, 0.1f);
  } else if (unlocked) {
    if (merged(CLUNK_GEAR)) thump(GEAR_LOCK, setting(GEAR_LOCK, "unlock", 0.5f), 0.08f);
  }
  // Flap/slat motor stop tick
  for (int d : {FLAP_RATE, SLAT_RATE})
    if (fell(d, MOTOR_STOPPED)) thump(FLAP_MOTOR, setting(FLAP_MOTOR, "tick", 0.5f), 0.04f, 40.0f);
  // Engine light-off: fuel on during start
  for (int d = FUEL_CO_0; d <= FUEL_CO_1; d++)
    if (rose(d, 0.5f)) thump(ENGINE_START, 1.0f, 0.15f);
  // Ground spoilers deploying on the ground
  if (on_ground()) {
    for (int d : {SPOILER_1, SPOILER_6})
      if (rose(d, 0.5f * SPOILER_DEPLOYED) && merged(CLUNK_SPOILERS)) thump(GROUND_SPOILERS, 1.0f, 0.1f);
  }
}

void Sim::heave_arm(double dt) {
  // Flap lever moved to a higher setting, airborne: extending balloons,
  // retracting sinks. Captures without the lever arm on any flap or slat travel
  if (!on_ground()) {
    bool extend = changed_with_prev(FLAP_LEVER) && val_[FLAP_LEVER] > prev_val_[FLAP_LEVER];
    if (!has(FLAP_LEVER))
      for (int d : {FLAP_RATE, SLAT_RATE}) extend = extend || rose(d, MOTOR_STOPPED);
    if (extend) flap_until_ = t_ + setting(HEAVE, "flap_arm_s", 6.0f);
  }
  // Takeoff roll past the rotation speed, held on through lift-off
  if (on_ground() && v(IAS) > setting(HEAVE, "rotate_ias", 100.0f) && t_ - touchdown_at_ > ROLLOUT_S)
    rotate_until_ = t_ + setting(HEAVE, "liftoff_s", 5.0f);
  // Rolling into a turn, airborne: g rises with bank. A roll counts once its
  // bank change passes roll_deg, so turbulence rocking doesn't
  float p = v(ROLL_RATE) * RAD_TO_DEG;
  if (on_ground() || std::fabs(p) < ROLLING_DPS || (p > 0) != (rolled_ > 0)) rolled_ = 0;
  if (!on_ground() && std::fabs(p) >= ROLLING_DPS) {
    rolled_ += p * dt;
    if (std::fabs(rolled_) >= setting(HEAVE, "roll_deg", 10.0f))
      roll_until_ = t_ + setting(HEAVE, "roll_arm_s", 4.0f);
  }
}

float Sim::brake(bool ground) const {
  if (!ground || v(PARK_BRAKE_FLAG) > 0.5f) return 0.0f;
  float applied = std::max({n(TOT_LEFT_BRAKE), n(TOT_RIGHT_BRAKE), n(SIM_PARKBRAKE)});
  if (applied < BRAKING) return 0.0f;
  return clamp01(v(G_AXIL) / FULL_BRAKE_DECEL_G);
}

int Sim::mute_reasons() const {
  int r = 0;
  if (!online_) r |= MUTE_OFFLINE;
  if (v(PAUSED) != 0) r |= MUTE_PAUSED;
  if (v(IN_REPLAY) != 0) r |= MUTE_REPLAY;
  if (v(CRASHED) != 0) r |= MUTE_CRASHED;
  return r;
}

bool Sim::quiet() const {
  if (quiet_mode_ == QUIET_ON) return true;
  if (quiet_mode_ == QUIET_AUTO) {
    int phase = (int)v(AP_PHASE);
    return !on_ground() && (phase == PHASE_CLIMB || phase == PHASE_CRUISE);
  }
  return false;
}

void Sim::snapshot(Params &p) const {
  float gs_kt = v(GROUNDSPEED) * MS_TO_KT;
  bool ground = on_ground();
  p.clear();
  p.v[GS_KT] = gs_kt;
  p.v[IAS_KT] = v(IAS);
  p.v[ON_GROUND] = ground ? 1.0f : 0.0f;
  p.v[QUIET] = quiet() ? 1.0f : 0.0f;
  // Rolling: ToLiss's own level, or ground speed until it arrives
  p.v[ROLL] = has(MLG_ROLL) ? n(MLG_ROLL) : (ground ? clamp01(gs_kt / 120) : 0.0f);
  for (int i = 0; i < 2; i++) {
    p.v[N1_0 + i] = n(N1_ARRAY_0 + i);
    p.v[REV_0 + i] = n(REV_DEPLOY_0 + i);
    p.v[SPOOL_0 + i] = n(SPOOL_UP_0 + i);
    p.v[STARTER_0 + i] = n(START_T3_0 + i);
    p.v[COMB_0 + i] = n(START_COMB_T3_0 + i);
    p.v[N2_0 + i] = clamp01(v(ENG_N2_0 + i) / RUNNING_N2);
  }
  // g_axil is positive when slowing down
  p.v[ACCEL_G] = ground ? -v(G_AXIL) : 0.0f;
  p.v[APU_N] = n(APU_SPEED);
  p.v[PTU_VOL] = v(PTU_SOUND) > 0 ? n(PTU_VOLUME) : 0.0f;
  p.v[BRAKE] = brake(ground);
  p.v[BRAKE_FAN_VOL] = n(BRAKE_FAN_VOLUME);
  p.v[SKID] = std::max({n(SKID_0), n(SKID_1), n(SKID_2)});
  p.v[G_NRML] = v(G_NRML_DREF, 1.0f);
  p.v[WAKE_TURB] = n(WAKE_EFFECT);
  // Speedbrake buffet: flight spoiler deflection × airspeed, airborne
  p.v[SPEEDBRAKE_BUFFET] = ground ? 0.0f : n(SPOILER_POS_4) * clamp01(v(IAS) / 250);
  p.v[STALL_WARNING] = n(STALL_RATIO);
  p.v[GEAR_TRANSIT_VOL] = n(LG_EXT_RET);
  p.v[GEAR_RATTLE_VOL] = n(LG_RATTLE);
  p.v[FLAP_MOTOR_RATE] = std::max(n(FLAP_RATE), n(SLAT_RATE));
  // Airborne only: ground roll carries the feel on the ground
  p.v[AIRFLOW_VOL] = ground ? 0.0f : n(WIND_VOL);
  // Flap buffet: deflection × dynamic pressure, airborne
  float q = v(IAS) / FLAP_FULL_IAS;
  p.v[FLAP_BUFFET_LEVEL] = ground ? 0.0f : clamp01(n(FLAP_RATIO) * q * q);
  // Airframe shake held off after contact or lift-off: the touchdown thump
  // carries the impact, and the bounce float isn't vibration
  float hold_s = setting(AIRFRAME, "hold_s", 2.0f);
  p.v[AIRFRAME_GATE] = ground_changed_ && t_ - ground_changed_at_ < hold_s ? 0.0f : 1.0f;
  // Flaps and turns airborne only, so the gate is shut at touchdown
  bool air_arm = !ground && t_ < std::max(flap_until_, roll_until_);
  p.v[HEAVE_ARM] = air_arm || t_ < rotate_until_ ? 1.0f : 0.0f;
}

}  // namespace shaker
