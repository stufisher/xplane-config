#include "dsp.h"

#include <algorithm>

namespace shaker {

void Biquad::set(float nb0, float nb1, float nb2, float a0, float na1, float na2) {
  b0 = nb0 / a0;
  b1 = nb1 / a0;
  b2 = nb2 / a0;
  a1 = na1 / a0;
  a2 = na2 / a0;
}

void Biquad::lowpass(float hz, float q, float fs) {
  float w0 = TWO_PI * hz / fs, c = std::cos(w0), alpha = std::sin(w0) / (2 * q);
  set((1 - c) / 2, 1 - c, (1 - c) / 2, 1 + alpha, -2 * c, 1 - alpha);
}

void Biquad::highpass(float hz, float q, float fs) {
  float w0 = TWO_PI * hz / fs, c = std::cos(w0), alpha = std::sin(w0) / (2 * q);
  set((1 + c) / 2, -(1 + c), (1 + c) / 2, 1 + alpha, -2 * c, 1 - alpha);
}

void Biquad::bandpass(float hz, float q, float fs) {
  float w0 = TWO_PI * hz / fs, c = std::cos(w0), alpha = std::sin(w0) / (2 * q);
  set(alpha, 0, -alpha, 1 + alpha, -2 * c, 1 - alpha);
}

void Biquad::peaking(float hz, float gain_db, float q, float fs) {
  float a = std::pow(10.0f, gain_db / 40.0f);
  float w0 = TWO_PI * hz / fs, c = std::cos(w0), alpha = std::sin(w0) / (2 * q);
  set(1 + alpha * a, -2 * c, 1 - alpha * a, 1 + alpha / a, -2 * c, 1 - alpha / a);
}

void PeakLimiter::process(float *x, int n) {
  if (n <= 0) return;
  float peak = 0;
  for (int i = 0; i < n; i++) peak = std::max(peak, std::fabs(x[i]));
  float limit = peak > 0 ? std::min(1.0f, ceiling / peak) : 1.0f;
  if (limit <= gain) {
    gain = limit;
    for (int i = 0; i < n; i++) x[i] *= limit;
    return;
  }
  float rel = gain + (1 - gain) * (1 - std::exp(-(float)n / release_tau));
  float target = std::min(limit, rel);
  float step = (target - gain) / (float)n;
  for (int i = 0; i < n; i++) x[i] *= gain + step * (float)(i + 1);
  gain = target;
}

void RmsLimiter::init(float threshold_db, float window_s, float attack_s, float release_s,
                      float fs, int blocksize) {
  // Relative to a full-scale sine (power 0.5)
  threshold = 0.5f * std::pow(10.0f, threshold_db / 10.0f);
  size_t blocks = std::max<size_t>(1, (size_t)std::ceil(window_s * fs / (float)blocksize));
  sumsq_.assign(blocks, 0.0);
  // Starts as a window of silence
  count_.assign(blocks, (double)blocksize);
  i_ = 0;
  attack = attack_s * fs;
  release = release_s * fs;
  gain = 1;
  mean_power = 0;
}

void RmsLimiter::process(float *x, int n) {
  if (n <= 0) return;
  double ss = 0;
  for (int i = 0; i < n; i++) ss += (double)x[i] * x[i];
  sumsq_[i_] = ss;
  count_[i_] = n;
  i_ = (i_ + 1) % sumsq_.size();
  double total = 0, count = 0;
  for (size_t i = 0; i < sumsq_.size(); i++) {
    total += sumsq_[i];
    count += count_[i];
  }
  mean_power = (float)(total / count);
  float target = mean_power > threshold ? std::sqrt(threshold / mean_power) : 1.0f;
  float tau = target < gain ? attack : release;
  float next = target + (gain - target) * std::exp(-(float)n / tau);
  float step = (next - gain) / (float)n;
  for (int i = 0; i < n; i++) x[i] *= gain + step * (float)(i + 1);
  gain = next;
}

}  // namespace shaker
