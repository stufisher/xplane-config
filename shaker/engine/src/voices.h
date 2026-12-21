#pragma once
// Synthesis primitives, one sample at a time

#include <cstdint>

#include "dsp.h"

namespace shaker {

// xorshift32 white noise, unit variance
struct Rng {
  uint32_t s = 0x9E3779B9u;

  void seed(uint32_t v) { s = v ? v : 0x9E3779B9u; }
  inline float uniform() {  // -1..1
    s ^= s << 13;
    s ^= s >> 17;
    s ^= s << 5;
    return (float)(int32_t)s * (1.0f / 2147483648.0f);
  }
  inline float white() { return 1.7320508f * uniform(); }
};

// Each voice seeds its noise from this, so voices differ
uint32_t next_seed();

// Phase-continuous sine with smoothed frequency and level
struct Tone {
  float fs = 48000, phase = 0;
  Smoother hz, level;

  void init(float sr, float f, float lv = 0, float smooth_s = 0.03f) {
    fs = sr;
    hz.init(smooth_s, sr, f);
    level.init(smooth_s, sr, lv);
  }
  inline float next(float f, float lv) {
    phase += hz.step(f) * (TWO_PI / fs);
    if (phase >= TWO_PI) phase -= TWO_PI;
    return level.step(lv) * std::sin(phase);
  }
  bool idle(float lv) const { return lv <= 0 && level.value < 1e-4f; }
};

// One-shot: raised-cosine attack, sine at hz, exponential decay
struct Thump {
  bool active = false;
  int t = 0, attack = 1, end = 0;
  float amp = 0, w = 0, phase = 0, env = 1, decay = 1;

  void start(float a, float hz, float tau_s, float fs);
  inline float next() {
    float e;
    if (t < attack) {
      e = 0.5f * (1.0f - std::cos(PI * (float)t / (float)attack));
    } else {
      e = env;
      env *= decay;
    }
    float y = amp * e * std::sin(phase);
    phase += w;
    if (phase >= TWO_PI) phase -= TWO_PI;
    if (++t >= end) active = false;
    return y;
  }
};

// Fixed set of thump voices; when all are busy the oldest is reused
struct ThumpPool {
  static constexpr int SIZE = 16;
  Thump voices[SIZE];
  float fs = 48000;

  void trigger(float amp, float hz, float tau_s);
  void render_into(float *out, int n);
};

// White noise through a band-pass, level ~ a sine of the same amplitude
struct BandNoise {
  float fs = 48000, hz = 40, q = 1, norm = 1;
  Smoother level;
  Biquad bp;
  Rng rng;

  void init(float sr, float f, float qq, float smooth_s = 0.05f);
  // Retunes once per block if the centre or Q moved
  void tune(float f, float qq);
  inline float next(float lv) { return level.step(lv) * norm * bp.process(rng.white()); }
  bool idle(float lv) const { return lv <= 0 && level.value < 1e-4f; }
};

// Random modulation in a low band, roughly -1..1
struct NoiseLFO {
  BandNoise noise;

  void init(float fs, float lo_hz, float hi_hz);
  inline float next() {
    float y = noise.next(1.0f) * 0.70710678f;
    return y < -1.0f ? -1.0f : y > 1.0f ? 1.0f : y;
  }
};

// Repeating smooth pulses: raised-cosine gate at rate_hz with duty
struct Bark {
  float fs = 48000, phase = 0;

  inline float next(float rate_hz, float duty) {
    phase += rate_hz / fs;
    phase -= std::floor(phase);
    return phase < duty ? 0.5f - 0.5f * std::cos(TWO_PI * phase / duty) : 0.0f;
  }
};

// Slow random value around 0 (about -1..1), updated once per block
struct Wander {
  float fs = 48000, tau = 1, value = 0;
  Rng rng;

  void init(float sr, float tau_s) {
    fs = sr;
    tau = tau_s;
    rng.seed(next_seed());
  }
  float step(int n) {
    float k = 1.0f - std::exp(-(float)n / (tau * fs));
    value += (rng.white() * 1.5f - value) * k;
    return value < -1.0f ? -1.0f : value > 1.0f ? 1.0f : value;
  }
};

}  // namespace shaker
