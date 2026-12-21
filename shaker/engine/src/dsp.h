#pragma once
// Per-sample filters, smoothers and the output limiters, all in float so
// the same code runs on an ESP32 FPU

#include <cmath>
#include <vector>

namespace shaker {

constexpr float PI = 3.14159265358979f;
constexpr float TWO_PI = 2.0f * PI;

inline float clamp01(float x) { return x < 0.0f ? 0.0f : x > 1.0f ? 1.0f : x; }
inline float db_to_lin(float db) { return std::pow(10.0f, db / 20.0f); }

// Transposed direct form II biquad, RBJ cookbook designs
struct Biquad {
  float b0 = 1, b1 = 0, b2 = 0, a1 = 0, a2 = 0;
  float z1 = 0, z2 = 0;

  inline float process(float x) {
    float y = b0 * x + z1;
    z1 = b1 * x - a1 * y + z2;
    z2 = b2 * x - a2 * y;
    return y;
  }
  void reset() { z1 = z2 = 0; }
  // Coefficients only; the state carries over
  void set(float nb0, float nb1, float nb2, float a0, float na1, float na2);
  void lowpass(float hz, float q, float fs);
  void highpass(float hz, float q, float fs);
  // Peak gain 1 at hz
  void bandpass(float hz, float q, float fs);
  void peaking(float hz, float gain_db, float q, float fs);
};

// One-pole smoother toward a target
struct Smoother {
  float a = 0, value = 0;

  Smoother() = default;
  Smoother(float tau_s, float fs, float v = 0) { init(tau_s, fs, v); }
  void init(float tau_s, float fs, float v = 0) {
    a = tau_s > 0 ? std::exp(-1.0f / (tau_s * fs)) : 0.0f;
    value = v;
  }
  inline float step(float target) {
    value = target + (value - target) * a;
    return value;
  }
};

// Instant attack, exponential release; a block's gain never lets its peak
// exceed the ceiling
struct PeakLimiter {
  float ceiling = 0.9f, release_tau = 1, gain = 1;

  void init(float ceil, float release_ms, float fs) {
    ceiling = ceil;
    release_tau = release_ms / 1000.0f * fs;
    gain = 1;
  }
  void process(float *x, int n);
};

// Keeps the mean power over a window at or below a threshold, with slow
// attack and release
struct RmsLimiter {
  float threshold = 0.5f, attack = 1, release = 1, gain = 1, mean_power = 0;

  void init(float threshold_db, float window_s, float attack_s, float release_s, float fs,
            int blocksize);
  void process(float *x, int n);

 private:
  std::vector<double> sumsq_, count_;
  size_t i_ = 0;
};

}  // namespace shaker
