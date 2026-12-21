#pragma once
// Continuous effects, rendered from the params snapshot into the
// continuous bus; thumps arrive as events instead

#include <memory>
#include <vector>

#include "config.h"
#include "params.h"
#include "voices.h"

namespace shaker {

class EffectBase {
 public:
  EffectBase(const Config &config, int effect) : config_(config), effect_(effect) {}
  virtual ~EffectBase() = default;
  // Read live, so gains tuned at run time apply
  float gain() const { return config_.gain[effect_]; }
  int effect() const { return effect_; }
  virtual void render(const Params &p, float *cont, int n) = 0;
  // Reads the effect's settings; called at construction and again after
  // a setting changes, on the audio side
  virtual void configure() {}
  // Mixed with the thumps, after the resonance cut
  virtual bool thump_bus() const { return false; }

 protected:
  float get(const char *key, float def) const { return config_.get(effect_, key, def); }
  const Config &config_;
  int effect_;
};

// Every continuous effect, in mix order
std::vector<std::unique_ptr<EffectBase>> build_effects(const Config &config, float fs);

}  // namespace shaker
