#include "effects.h"

#include <algorithm>
#include <cmath>

namespace shaker {

namespace {

// Band noise whose level follows one param
class NoiseEffect : public EffectBase {
 public:
  NoiseEffect(const Config &c, int effect, float fs, int param, float hz, float q)
      : EffectBase(c, effect), param_(param), hz_def_(hz), q_def_(q) {
    noise_.init(fs, get("hz", hz), get("q", q));
  }
  void configure() override { noise_.tune(get("hz", hz_def_), get("q", q_def_)); }
  virtual float level(const Params &p) const { return gain() * p[param_]; }
  void render(const Params &p, float *cont, int n) override {
    float lv = level(p);
    if (noise_.idle(lv)) return;
    for (int i = 0; i < n; i++) cont[i] += noise_.next(lv);
  }

 protected:
  int param_;
  float hz_def_, q_def_;
  BandNoise noise_;
};

// Carrier with random amplitude wobble in lo..hi Hz, level from one param
class BuffetEffect : public EffectBase {
 public:
  BuffetEffect(const Config &c, int effect, float fs, int param, float carrier_hz, float lo_hz,
               float hi_hz, float depth)
      : EffectBase(c, effect), param_(param), hz_def_(carrier_hz), depth_def_(depth) {
    BuffetEffect::configure();
    carrier_.init(fs, hz_);
    lfo_.init(fs, lo_hz, hi_hz);
  }
  void configure() override {
    hz_ = get("carrier_hz", hz_def_);
    depth_ = get("depth", depth_def_);
  }
  virtual float level(const Params &p) const { return gain() * p[param_]; }
  void render(const Params &p, float *cont, int n) override {
    float lv = level(p);
    if (carrier_.idle(lv)) return;
    for (int i = 0; i < n; i++) {
      float env = (1 - depth_) + depth_ * (0.5f + 0.5f * lfo_.next());
      cont[i] += carrier_.next(hz_, lv) * env;
    }
  }

 protected:
  int param_;
  float hz_def_, depth_def_, hz_, depth_;
  Tone carrier_;
  NoiseLFO lfo_;
};

// Rolling rumble: band noise rising 30 → 60 Hz with ground speed
class GroundRoll : public EffectBase {
 public:
  GroundRoll(const Config &c, float fs) : EffectBase(c, GROUND_ROLL) { noise_.init(fs, 30, 1.4f); }
  void render(const Params &p, float *cont, int n) override {
    float lv = gain() * p[ROLL];
    if (noise_.idle(lv)) return;
    noise_.tune(30 + 30 * clamp01(p[GS_KT] / 120), 1.4f);
    for (int i = 0; i < n; i++) cont[i] += noise_.next(lv);
  }

 private:
  BandNoise noise_;
};

// Engines fade out over about this long when quiet starts, and back in after
constexpr float QUIET_FADE_S = 2.0f;

// Per engine: tone at base + span·N1 (engines detuned), slow pitch wander and
// a noise layer; level ∝ N1^1.5, lifted by spool-up, faded out while quiet
class Engines : public EffectBase {
 public:
  Engines(const Config &c, float fs) : EffectBase(c, ENGINES), fs_(fs) {
    Engines::configure();
    for (int i = 0; i < 2; i++) {
      tones_[i].init(fs, base_);
      noises_[i].init(fs, base_, 1.5f);
      wander_[i].init(fs, 1.0f);
    }
  }
  void configure() override {
    base_ = get("base_hz", 35);
    span_ = get("span_hz", 30);
    detune_ = get("detune_hz", 1.5f);
    jitter_ = get("jitter_hz", 1.0f);
    surge_ = get("spool_surge", 0.5f);
  }
  void render(const Params &p, float *cont, int n) override {
    float target = p[QUIET] > 0.5f ? 0.0f : 1.0f;
    audible_ = target + (audible_ - target) * std::exp(-(float)n / (QUIET_FADE_S / 3 * fs_));
    for (int i = 0; i < 2; i++) {
      float n1 = p[N1_0 + i];
      float lv = gain() * audible_ * std::pow(n1, 1.5f) * (1 + surge_ * p[SPOOL_0 + i]);
      Tone &tone = tones_[i];
      BandNoise &noise = noises_[i];
      if (tone.idle(lv) && noise.idle(lv)) continue;
      float hz = base_ + span_ * n1 + (i ? detune_ : -detune_);
      hz += jitter_ * wander_[i].step(n);
      noise.tune(hz, 1.5f);
      for (int k = 0; k < n; k++) cont[k] += tone.next(hz, lv) + noise.next(0.5f * lv);
    }
  }

 private:
  float fs_, base_, span_, detune_, jitter_, surge_;
  // 1 audible, 0 quiet; stepped once per block, the tones smooth within it
  float audible_ = 1.0f;
  Tone tones_[2];
  BandNoise noises_[2];
  Wander wander_[2];
};

// Per engine, pitch rising with N2: starter whine, then combustion rumble
class EngineStart : public EffectBase {
 public:
  EngineStart(const Config &c, float fs) : EffectBase(c, ENGINE_START) {
    for (int i = 0; i < 2; i++) {
      starter_[i].init(fs, 20.0f, 0.0f, 0.2f);
      comb_[i].init(fs, 30.0f, 1.5f);
    }
  }
  void render(const Params &p, float *cont, int n) override {
    for (int i = 0; i < 2; i++) {
      float hz = 20 + 25 * p[N2_0 + i];
      float lv = 0.4f * gain() * p[STARTER_0 + i];
      if (!starter_[i].idle(lv))
        for (int k = 0; k < n; k++) cont[k] += starter_[i].next(hz, lv);
      lv = 0.6f * gain() * p[COMB_0 + i];
      if (!comb_[i].idle(lv)) {
        comb_[i].tune(hz, 1.5f);
        for (int k = 0; k < n; k++) cont[k] += comb_[i].next(lv);
      }
    }
  }

 private:
  Tone starter_[2];
  BandNoise comb_[2];
};

// Rough wide-band roar ∝ reverser deployment × N1
class Reverse : public EffectBase {
 public:
  Reverse(const Config &c, float fs) : EffectBase(c, REVERSE) { noise_.init(fs, 50, 0.6f); }
  void render(const Params &p, float *cont, int n) override {
    float lv = 0;
    for (int i = 0; i < 2; i++) lv = std::max(lv, p[REV_0 + i] * std::max(p[N1_0 + i], 0.3f));
    lv *= gain();
    if (noise_.idle(lv)) return;
    for (int k = 0; k < n; k++) cont[k] += noise_.next(lv);
  }

 private:
  BandNoise noise_;
};

// Low push while accelerating on the ground
class TakeoffShove : public NoiseEffect {
 public:
  TakeoffShove(const Config &c, float fs) : NoiseEffect(c, TAKEOFF_SHOVE, fs, ACCEL_G, 30, 2) {}
  float level(const Params &p) const override {
    float g = p[ACCEL_G];
    return g > 0.1f ? gain() * clamp01((g - 0.1f) / 0.25f) : 0.0f;
  }
};

// Faint steady hum ∝ APU speed
class Apu : public EffectBase {
 public:
  Apu(const Config &c, float fs) : EffectBase(c, APU) {
    Apu::configure();
    tone_.init(fs, hz_, 0, 0.5f);
  }
  void configure() override { hz_ = get("hz", 55); }
  void render(const Params &p, float *cont, int n) override {
    float lv = gain() * p[APU_N];
    if (tone_.idle(lv)) return;
    for (int k = 0; k < n; k++) cont[k] += tone_.next(hz_, lv);
  }

 private:
  float hz_;
  Tone tone_;
};

// The PTU bark: a carrier gated by repeating pulses
class Ptu : public EffectBase {
 public:
  Ptu(const Config &c, float fs) : EffectBase(c, PTU) {
    Ptu::configure();
    tone_.init(fs, hz_, 0, 0.05f);
    bark_.fs = fs;
  }
  void configure() override {
    hz_ = get("carrier_hz", 45);
    rate_ = get("bark_hz", 3.5f);
    duty_ = get("duty", 0.5f);
  }
  void render(const Params &p, float *cont, int n) override {
    float lv = gain() * p[PTU_VOL];
    if (tone_.idle(lv)) return;
    for (int k = 0; k < n; k++) cont[k] += tone_.next(hz_, lv) * bark_.next(rate_, duty_);
  }

 private:
  float hz_, rate_, duty_;
  Tone tone_;
  Bark bark_;
};

// Judder ∝ braking × speed (full from 30 kt, gone below ~5 kt), harsher
// when skidding
class Brakes : public BuffetEffect {
 public:
  Brakes(const Config &c, float fs) : BuffetEffect(c, BRAKES, fs, BRAKE, 40, 8, 15, 0.7f) {}
  float level(const Params &p) const override {
    float gs = p[GS_KT];
    float speed = std::min(clamp01(gs / 30), clamp01((gs - 2) / 3));
    return gain() * p[BRAKE] * speed * (1 + p[SKID]);
  }
};

// Airborne only: the fast part of g_nrml (g minus its 2 s average), past a
// deadzone, drives a low carrier
class Turbulence : public EffectBase {
 public:
  Turbulence(const Config &c, float fs) : EffectBase(c, TURBULENCE) {
    Turbulence::configure();
    fast_.init(0.02f, fs, 1);
    slow_.init(2.0f, fs, 1);
    airborne_.init(0.3f, fs);
    carrier_.init(fs, hz_);
  }
  void configure() override {
    deadzone_ = get("deadzone_g", 0.02f);
    full_ = get("full_scale_g", 0.15f);
    hz_ = get("carrier_hz", 28);
  }
  void render(const Params &p, float *cont, int n) override {
    float g = p[G_NRML], air_target = 1 - p[ON_GROUND];
    bool any = false;
    for (int k = 0; k < n; k++) {
      float hp = fast_.step(g) - slow_.step(g);
      float air = airborne_.step(air_target);
      env_[k] = clamp01((std::fabs(hp) - deadzone_) / full_) * air;
      any = any || env_[k] > 0;
    }
    if (!any) return;
    float lv = gain();
    for (int k = 0; k < n; k++) cont[k] += carrier_.next(hz_, lv) * env_[k];
  }
  static constexpr int MAX_N = 1024;

 private:
  float deadzone_, full_, hz_;
  Smoother fast_, slow_, airborne_;
  Tone carrier_;
  float env_[MAX_N];
};

// Measured airframe shake, ground and air: the fast part of g_nrml (g minus
// its short average) past a deadzone drives a low carrier. Ground and air
// have their own deadzone and full scale, as grass at taxi speed is ~10x
// below real turbulence
class Airframe : public EffectBase {
 public:
  Airframe(const Config &c, float fs) : EffectBase(c, AIRFRAME), fs_(fs) {
    fast_.init(0.02f, fs, 1);
    slow_.value = 1;
    Airframe::configure();
    gate_.init(0.1f, fs);
    carrier_.init(fs, hz_);
  }
  void configure() override {
    ground_dz_ = get("ground_deadzone_g", 0.008f);
    ground_full_ = get("ground_full_scale_g", 0.08f);
    air_dz_ = get("air_deadzone_g", 0.01f);
    air_full_ = get("air_full_scale_g", 0.15f);
    hz_ = get("carrier_hz", 28);
    // Keeps the running average
    slow_.init(get("window_s", 0.5f), fs_, slow_.value);
  }
  void render(const Params &p, float *cont, int n) override {
    float g = p[G_NRML], gate_target = p[AIRFRAME_GATE];
    bool ground = p[ON_GROUND] > 0.5f;
    float dz = ground ? ground_dz_ : air_dz_, full = ground ? ground_full_ : air_full_;
    // Closes at once, so no part of the impact leaks; fades back in
    if (gate_target < gate_.value) gate_.value = gate_target;
    bool any = false;
    for (int k = 0; k < n; k++) {
      float hp = fast_.step(g) - slow_.step(g);
      float gate = gate_.step(gate_target);
      env_[k] = clamp01((std::fabs(hp) - dz) / full) * gate;
      any = any || env_[k] > 0;
    }
    if (!any) return;
    float lv = gain();
    for (int k = 0; k < n; k++) cont[k] += carrier_.next(hz_, lv) * env_[k];
  }
  static constexpr int MAX_N = 1024;

 private:
  float fs_, ground_dz_, ground_full_, air_dz_, air_full_, hz_;
  Smoother fast_, slow_, gate_;
  Tone carrier_;
  float env_[MAX_N];
};

// Felt pitch-up: a slow rise in g_nrml (g's short average over its long one)
// swells a carrier, only while the sim arms it for flap or slat travel or
// rotation, so gusts don't heave
class Heave : public EffectBase {
 public:
  Heave(const Config &c, float fs) : EffectBase(c, HEAVE), fs_(fs) {
    Heave::configure();
    gate_.init(0.3f, fs);
    carrier_.init(fs, hz_);
  }
  void configure() override {
    dz_ = get("deadzone_g", 0.02f);
    full_ = get("full_scale_g", 0.12f);
    hz_ = get("hz", 22);
    fast_a_ = std::exp(-1.0 / (get("rise_s", 0.3f) * fs_));
    slow_a_ = std::exp(-1.0 / (get("window_s", 3.0f) * fs_));
  }
  bool thump_bus() const override { return true; }
  void render(const Params &p, float *cont, int n) override {
    float g = p[G_NRML], arm = p[HEAVE_ARM];
    // Closes at once, so nothing after disarming leaks; fades in
    if (arm < gate_.value) gate_.value = arm;
    bool any = false;
    for (int k = 0; k < n; k++) {
      fast_ = g + (fast_ - g) * fast_a_;
      slow_ = g + (slow_ - g) * slow_a_;
      env_[k] = clamp01(((float)(fast_ - slow_) - dz_) / full_) * gate_.step(arm);
      any = any || env_[k] > 0;
    }
    if (!any) return;
    float lv = gain();
    for (int k = 0; k < n; k++) cont[k] += carrier_.next(hz_, lv) * env_[k];
  }
  static constexpr int MAX_N = 1024;

 private:
  float fs_, dz_, full_, hz_;
  // Double: the 3 s average's coefficient is within float precision of 1
  double fast_ = 1, slow_ = 1, fast_a_, slow_a_;
  Smoother gate_;
  Tone carrier_;
  float env_[MAX_N];
};

// Motor hum with slight pitch wander while flaps or slats move
class FlapMotor : public EffectBase {
 public:
  FlapMotor(const Config &c, float fs) : EffectBase(c, FLAP_MOTOR) {
    FlapMotor::configure();
    tone_.init(fs, hz_, 0, 0.08f);
    wander_.init(fs, 0.3f);
  }
  void configure() override { hz_ = get("hz", 55); }
  void render(const Params &p, float *cont, int n) override {
    float lv = gain() * p[FLAP_MOTOR_RATE];
    if (tone_.idle(lv)) return;
    float hz = hz_ + 1.5f * wander_.step(n);
    for (int k = 0; k < n; k++) cont[k] += tone_.next(hz, lv);
  }

 private:
  float hz_;
  Tone tone_;
  Wander wander_;
};

}  // namespace

std::vector<std::unique_ptr<EffectBase>> build_effects(const Config &c, float fs) {
  std::vector<std::unique_ptr<EffectBase>> v;
  v.emplace_back(new GroundRoll(c, fs));
  v.emplace_back(new Engines(c, fs));
  v.emplace_back(new EngineStart(c, fs));
  v.emplace_back(new Reverse(c, fs));
  v.emplace_back(new TakeoffShove(c, fs));
  v.emplace_back(new Apu(c, fs));
  v.emplace_back(new Ptu(c, fs));
  v.emplace_back(new Brakes(c, fs));
  v.emplace_back(new Turbulence(c, fs));
  v.emplace_back(new BuffetEffect(c, WAKE, fs, WAKE_TURB, 30, 4, 10, 0.8f));
  v.emplace_back(new BuffetEffect(c, SPEEDBRAKE, fs, SPEEDBRAKE_BUFFET, 30, 6, 12, 0.6f));
  v.emplace_back(new BuffetEffect(c, STALL, fs, STALL_WARNING, 25, 10, 15, 0.8f));
  v.emplace_back(new NoiseEffect(c, GEAR_TRANSIT, fs, GEAR_TRANSIT_VOL, 55, 1.2f));
  v.emplace_back(new NoiseEffect(c, GEAR_RATTLE, fs, GEAR_RATTLE_VOL, 70, 1.0f));
  v.emplace_back(new FlapMotor(c, fs));
  v.emplace_back(new NoiseEffect(c, BRAKE_FAN, fs, BRAKE_FAN_VOL, 45, 3));
  v.emplace_back(new NoiseEffect(c, AIRFLOW, fs, AIRFLOW_VOL, 35, 0.8f));
  v.emplace_back(new BuffetEffect(c, FLAP_BUFFET, fs, FLAP_BUFFET_LEVEL, 25, 3, 8, 0.5f));
  v.emplace_back(new Airframe(c, fs));
  v.emplace_back(new Heave(c, fs));
  return v;
}

}  // namespace shaker
