#pragma once
// Named params the effects read: the snapshot Sim builds

namespace shaker {

enum Param : int {
  GS_KT,
  IAS_KT,
  ON_GROUND,
  QUIET,
  ROLL,
  N1_0,
  N1_1,
  REV_0,
  REV_1,
  SPOOL_0,
  SPOOL_1,
  STARTER_0,
  STARTER_1,
  COMB_0,
  COMB_1,
  N2_0,
  N2_1,
  ACCEL_G,
  APU_N,
  PTU_VOL,
  BRAKE,
  BRAKE_FAN_VOL,
  SKID,
  G_NRML,
  WAKE_TURB,
  SPEEDBRAKE_BUFFET,
  STALL_WARNING,
  GEAR_TRANSIT_VOL,
  GEAR_RATTLE_VOL,
  FLAP_MOTOR_RATE,
  AIRFLOW_VOL,
  FLAP_BUFFET_LEVEL,
  AIRFRAME_GATE,
  HEAVE_ARM,
  PARAM_COUNT,
};

// Snapshot key names
extern const char *const PARAM_NAMES[PARAM_COUNT];

// Param index by name, -1 if unknown
int param_index(const char *name);

struct Params {
  float v[PARAM_COUNT];

  Params() { clear(); }
  // All 0 except g_nrml 1
  void clear();
  float operator[](int i) const { return v[i]; }
};

}  // namespace shaker
