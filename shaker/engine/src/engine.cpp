#include "engine.h"

#include <algorithm>
#include <cmath>

namespace shaker {

// Butterworth sections: order 2 high-pass, order 4 low-pass
static constexpr float Q_ORDER2 = 0.70710678f;
static constexpr float Q_ORDER4_A = 0.54119610f;
static constexpr float Q_ORDER4_B = 1.30656296f;
static constexpr float RESONANCE_Q = 2.0f;
// An effect starts sounding when a block peaks above SOUNDING_ON (-60 dBFS)
// and stops below SOUNDING_OFF (-80 dBFS), so fading noise doesn't flicker
static constexpr float SOUNDING_ON = 1e-3f;
static constexpr float SOUNDING_OFF = 1e-4f;

Engine::Engine(const Config &config, float fs) : config_(config), fs_(fs) {
  effects_ = build_effects(config_, fs);
  thumps_.fs = fs;
  hpf_.highpass(config_.hpf_hz, Q_ORDER2, fs);
  lpf1_.lowpass(config_.lpf_hz, Q_ORDER4_A, fs);
  lpf2_.lowpass(config_.lpf_hz, Q_ORDER4_B, fs);
  resonance_cut_.peaking(config_.resonance_hz, config_.resonance_cut_db, RESONANCE_Q, fs);
  rms_.init(config_.rms_threshold_db, config_.rms_window_s, config_.rms_attack_s,
            config_.rms_release_s, fs, config_.blocksize);
  peak_.init(config_.ceiling, config_.peak_release_ms, fs);
  thump_buf_.assign(MAX_BLOCK, 0.0f);
  cont_buf_.assign(MAX_BLOCK, 0.0f);
  fx_buf_.assign(MAX_BLOCK, 0.0f);
}

bool Engine::set_setting(int effect, const char *key, float value) {
  if (effect < 0 || effect >= EFFECT_COUNT || !config_.update(effect, key, value)) return false;
  reconfigure_.fetch_or(1u << effect);
  return true;
}

void Engine::set_params(const Params &p) {
  unsigned s = seq_.load(std::memory_order_relaxed);
  seq_.store(s + 1, std::memory_order_release);
  std::atomic_thread_fence(std::memory_order_release);
  pending_ = p;
  seq_.store(s + 2, std::memory_order_release);
}

void Engine::read_params() {
  unsigned before = seq_.load(std::memory_order_acquire);
  if (before == seen_ || (before & 1)) return;
  Params copy = pending_;
  std::atomic_thread_fence(std::memory_order_acquire);
  if (seq_.load(std::memory_order_relaxed) != before) return;  // torn: next block
  params_ = copy;
  seen_ = before;
}

void Engine::push_thump(float amp, float hz, float tau_s, int effect) {
  unsigned h = head_.load(std::memory_order_relaxed);
  if (h - tail_.load(std::memory_order_acquire) >= (unsigned)QUEUE) return;  // full: dropped
  queue_[h % QUEUE] = {amp, hz, tau_s, effect};
  head_.store(h + 1, std::memory_order_release);
}

void Engine::handle_events(bool silenced, int solo) {
  unsigned t = tail_.load(std::memory_order_relaxed);
  unsigned h = head_.load(std::memory_order_acquire);
  for (; t != h; t++) {
    if (silenced) continue;
    const ThumpEvent &ev = queue_[t % QUEUE];
    if (solo >= 0 && ev.effect != solo) continue;
    thumps_.trigger(ev.amp, ev.hz > 0 ? ev.hz : config_.resonance_hz, ev.tau_s);
    thumps_played_++;
    last_thump_effect_ = ev.effect;
    last_thump_amp_ = ev.amp;
  }
  tail_.store(t, std::memory_order_release);
}

void Engine::set_resonance(float hz) {
  config_.resonance_hz = hz;
  resonance_cut_.peaking(hz, config_.resonance_cut_db, RESONANCE_Q, fs_);
}

void Engine::chain(float *x, int n, bool bypass) {
  for (int i = 0; i < n; i++) x[i] = lpf2_.process(lpf1_.process(hpf_.process(x[i])));
  if (!bypass) {
    float g = config_.master_gain;
    for (int i = 0; i < n; i++) x[i] *= g;
    rms_.process(x, n);
    peak_.process(x, n);
  }
  float ceiling = config_.ceiling;
  for (int i = 0; i < n; i++) {
    float a = std::fabs(x[i]);
    if (a > ceiling) {
      // Rounding after the peak limiter can top the ceiling by a hair; only
      // real overshoots count as clips
      if (a > ceiling * 1.001f) clips_++;
      x[i] = x[i] > 0 ? ceiling : -ceiling;
    }
  }
}

void Engine::render(float *out, int n, const float *ext_thump, const float *ext_cont,
                    bool effects, bool bypass) {
  double sumsq = 0;
  for (int done = 0; done < n;) {
    int m = std::min(MAX_BLOCK, n - done);
    render_block(out + done, m, ext_thump ? ext_thump + done : nullptr,
                 ext_cont ? ext_cont + done : nullptr, effects, bypass);
    for (int i = 0; i < m; i++) sumsq += (double)out[done + i] * out[done + i];
    done += m;
  }
  out_rms_ = n > 0 ? (float)std::sqrt(sumsq / n) : 0.0f;
}

void Engine::render_block(float *out, int n, const float *ext_thump, const float *ext_cont,
                          bool effects, bool bypass) {
  read_params();
  if (uint32_t changed = reconfigure_.exchange(0)) {
    for (auto &e : effects_)
      if (changed & (1u << e->effect())) e->configure();
  }
  float *thump = thump_buf_.data(), *cont = cont_buf_.data();
  std::fill(thump, thump + n, 0.0f);
  std::fill(cont, cont + n, 0.0f);
  if (ext_thump)
    for (int i = 0; i < n; i++) thump[i] += ext_thump[i];
  if (ext_cont)
    for (int i = 0; i < n; i++) cont[i] += ext_cont[i];
  int solo = effects ? solo_.load() : -1;  // calibration thumps play through a solo
  // Each effect renders alone first, so the block knows which ones sound
  uint32_t sounding = 0, was = sounding_.load();
  if (effects) {
    float *fx = fx_buf_.data();
    for (auto &e : effects_) {
      if (e->gain() <= 0 || (solo >= 0 && e->effect() != solo)) continue;
      std::fill(fx, fx + n, 0.0f);
      e->render(params_, fx, n);
      float *bus = e->thump_bus() ? thump : cont;
      float peak = 0;
      for (int i = 0; i < n; i++) {
        bus[i] += fx[i];
        peak = std::max(peak, std::fabs(fx[i]));
      }
      uint32_t bit = 1u << e->effect();
      if (peak > ((was & bit) ? SOUNDING_OFF : SOUNDING_ON)) sounding |= bit;
    }
  }
  uint32_t started = sounding & ~was;
  for (int e = 0; started; e++, started >>= 1) {
    if (started & 1) {
      last_sound_effect_ = e;
      sounds_started_++;
    }
  }
  sounding_.store(sounding);

  // A calibration signal plays through a sim mute
  bool stopping = stopping_.load(), external = !effects;
  bool silenced = stopping || (muted_.load() && !external);
  handle_events(silenced, solo);
  thumps_.render_into(thump, n);

  if (!bypass)
    for (int i = 0; i < n; i++) cont[i] = resonance_cut_.process(cont[i]);
  for (int i = 0; i < n; i++) out[i] = thump[i] + cont[i];
  chain(out, n, bypass);

  // Fade: in from silence or out when stopping over START_FADE_S, mute over MUTE_FADE_S
  float target = silenced ? 0.0f : 1.0f;
  float fade_s = (stopping || fade_ == 0.0f) ? START_FADE_S : MUTE_FADE_S;
  float step = (float)n / (fade_s * fs_);
  float start = fade_;
  fade_ = target > start ? std::min(target, start + step) : std::max(target, start - step);
  float inc = n > 1 ? (fade_ - start) / (float)(n - 1) : 0.0f;
  for (int i = 0; i < n; i++) out[i] *= start + inc * (float)i;
}

float Engine::gain_reduction_db() const {
  float g = rms_.gain * peak_.gain;
  return g > 0 ? 20.0f * std::log10(g) : -120.0f;
}

}  // namespace shaker
