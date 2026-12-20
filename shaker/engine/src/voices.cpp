#include "voices.h"

#include <algorithm>

namespace shaker {

uint32_t next_seed() {
  static uint32_t seed = 0x12345678u;
  seed = seed * 1664525u + 1013904223u;
  return seed;
}

// Decay time constants after which a thump counts as silent
static constexpr float LENGTH_TAUS = 8.0f;
static constexpr float ATTACK_S = 0.005f;

void Thump::start(float a, float hz, float tau_s, float fs) {
  active = true;
  t = 0;
  amp = a;
  w = TWO_PI * hz / fs;
  phase = 0;
  env = 1;
  float tau = tau_s * fs;
  decay = std::exp(-1.0f / tau);
  attack = std::max(1, (int)(ATTACK_S * fs));
  end = (int)((float)attack + LENGTH_TAUS * tau);
}

void ThumpPool::trigger(float amp, float hz, float tau_s) {
  Thump *pick = nullptr;
  for (Thump &v : voices) {
    if (!v.active) {
      pick = &v;
      break;
    }
    if (pick == nullptr || v.t > pick->t) pick = &v;
  }
  pick->start(amp, hz, tau_s, fs);
}

void ThumpPool::render_into(float *out, int n) {
  for (Thump &v : voices) {
    if (!v.active) continue;
    for (int i = 0; i < n && v.active; i++) out[i] += v.next();
  }
}

void BandNoise::init(float sr, float f, float qq, float smooth_s) {
  fs = sr;
  level.init(smooth_s, sr);
  rng.seed(next_seed());
  hz = -1;
  tune(f, qq);
}

void BandNoise::tune(float f, float qq) {
  if (std::fabs(f - hz) <= 0.5f && std::fabs(qq - q) <= 0.05f) return;
  hz = f;
  q = qq;
  bp.bandpass(f, qq, fs);
  // Band-passed unit white noise has variance ~ pi * bandwidth / fs
  norm = 0.70710678f / std::sqrt(PI * (f / qq) / fs);
}

void NoiseLFO::init(float fs, float lo_hz, float hi_hz) {
  float centre = std::sqrt(lo_hz * hi_hz);
  noise.init(fs, centre, centre / std::max(hi_hz - lo_hz, 0.1f), 0.0f);
}

}  // namespace shaker
