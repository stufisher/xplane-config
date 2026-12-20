// Python module shaker_engine: the engine behind shaker.engine

#include <nanobind/nanobind.h>
#include <nanobind/ndarray.h>
#include <nanobind/stl/string.h>

#include <stdexcept>
#include <string>

#include "config.h"
#include "engine.h"
#include "params.h"
#include "sim.h"

namespace nb = nanobind;
using namespace shaker;

using Block = nb::ndarray<float, nb::ndim<1>, nb::c_contig, nb::device::cpu>;
using ConstBlock = nb::ndarray<const float, nb::ndim<1>, nb::c_contig, nb::device::cpu>;

static int effect_or_throw(const std::string &name) {
  int e = effect_index(name.c_str());
  if (e < 0) throw nb::value_error(("unknown effect " + name).c_str());
  return e;
}

NB_MODULE(shaker_engine, m) {
  m.doc() = "C++ shaker engine";

  nb::list effects, params;
  for (const char *name : EFFECT_NAMES) effects.append(name);
  for (const char *name : PARAM_NAMES) params.append(name);
  m.attr("EFFECTS") = effects;
  m.attr("PARAMS") = params;

  nb::class_<Config>(m, "Config")
      .def(nb::init<>())
      .def_rw("resonance_hz", &Config::resonance_hz)
      .def_rw("hpf_hz", &Config::hpf_hz)
      .def_rw("lpf_hz", &Config::lpf_hz)
      .def_rw("resonance_cut_db", &Config::resonance_cut_db)
      .def_rw("master_gain", &Config::master_gain)
      .def_rw("ceiling", &Config::ceiling)
      .def_rw("peak_release_ms", &Config::peak_release_ms)
      .def_rw("rms_window_s", &Config::rms_window_s)
      .def_rw("rms_threshold_db", &Config::rms_threshold_db)
      .def_rw("rms_attack_s", &Config::rms_attack_s)
      .def_rw("rms_release_s", &Config::rms_release_s)
      .def_rw("blocksize", &Config::blocksize)
      .def("set",
           [](Config &c, const std::string &effect, const std::string &key, float value) {
             return c.set(effect.c_str(), key.c_str(), value);
           },
           "Set an effect's gain or setting; False if the effect is unknown");

  nb::class_<Engine>(m, "Engine")
      .def(nb::init<const Config &, float>())
      .def("set_params",
           [](Engine &e, const nb::dict &d) {
             Params p;
             for (auto [k, v] : d) {
               int i = param_index(nb::cast<std::string>(k).c_str());
               if (i >= 0) p.v[i] = nb::cast<float>(v);
             }
             e.set_params(p);
           },
           "Whole params snapshot; unknown names are ignored")
      .def("push_thump",
           [](Engine &e, float amp, float hz, float tau_s, const std::string &effect) {
             e.push_thump(amp, hz, tau_s, effect_index(effect.c_str()));
           },
           nb::arg("amp"), nb::arg("hz"), nb::arg("tau_s"), nb::arg("effect") = "")
      .def("set_muted", &Engine::set_muted)
      .def("set_stopping", &Engine::set_stopping)
      .def("set_gain",
           [](Engine &e, const std::string &effect, float gain) {
             e.set_gain(effect_or_throw(effect), gain);
           })
      .def("set_solo",
           [](Engine &e, const std::string &effect) {
             e.set_solo(effect.empty() ? -1 : effect_or_throw(effect));
           },
           "Play one effect alone; \"\" for all")
      .def("set_setting",
           [](Engine &e, const std::string &effect, const std::string &key, float value) {
             return e.set_setting(effect_or_throw(effect), key.c_str(), value);
           },
           "Change an effect setting present in the config; False if it isn't there")
      .def("set_master_gain", &Engine::set_master_gain)
      .def("set_resonance", &Engine::set_resonance)
      .def(
          "render",
          [](Engine &e, Block out, nb::object thump, nb::object cont, bool effects, bool bypass) {
            int n = (int)out.shape(0);
            const float *t = nullptr, *c = nullptr;
            if (!thump.is_none()) {
              auto a = nb::cast<ConstBlock>(thump);
              if ((int)a.shape(0) != n) throw nb::value_error("thump length");
              t = a.data();
            }
            if (!cont.is_none()) {
              auto a = nb::cast<ConstBlock>(cont);
              if ((int)a.shape(0) != n) throw nb::value_error("cont length");
              c = a.data();
            }
            e.render(out.data(), n, t, c, effects, bypass);
          },
          nb::arg("out"), nb::arg("thump") = nb::none(), nb::arg("cont") = nb::none(),
          nb::arg("effects") = true, nb::arg("bypass") = false,
          "Render len(out) samples into out (float32)")
      .def_prop_ro("fs", &Engine::fs)
      .def_prop_ro("out_rms", &Engine::out_rms)
      .def_prop_ro("silent", &Engine::silent)
      .def_prop_ro("clips", &Engine::clips)
      .def_prop_ro("gain_reduction_db", &Engine::gain_reduction_db)
      .def_prop_ro("thumps_played", &Engine::thumps_played)
      .def_prop_ro("last_thump_amp", &Engine::last_thump_amp)
      .def_prop_ro("sounds_started", &Engine::sounds_started)
      .def_prop_ro("last_sound_effect",
                   [](const Engine &e) -> std::string {
                     int i = e.last_sound_effect();
                     return i >= 0 ? EFFECT_NAMES[i] : "";
                   })
      .def_prop_ro("sounding", [](const Engine &e) {
        nb::list names;
        uint32_t mask = e.sounding();
        for (int i = 0; i < EFFECT_COUNT; i++)
          if (mask & (1u << i)) names.append(EFFECT_NAMES[i]);
        return names;
      })
      .def_prop_ro("last_thump_effect", [](const Engine &e) -> std::string {
        int i = e.last_thump_effect();
        return i >= 0 ? EFFECT_NAMES[i] : "";
      });

  static const char *const QUIET_NAMES[] = {"off", "on", "auto"};

  nb::class_<Sim>(m, "Sim")
      .def(
          "__init__",
          [](Sim *s, const Engine &e) { new (s) Sim(e.config()); },
          nb::keep_alive<1, 2>(), "Reads gains and settings live from the engine's config")
      .def("set_online", &Sim::set_online)
      .def_prop_ro("online", &Sim::online)
      .def_prop_rw(
          "quiet_mode", [](const Sim &s) { return std::string(QUIET_NAMES[s.quiet_mode()]); },
          [](Sim &s, const std::string &m) {
            for (int i = 0; i < 3; i++)
              if (m == QUIET_NAMES[i]) return s.set_quiet_mode((QuietMode)i);
            throw nb::value_error(("unknown quiet mode " + m).c_str());
          })
      .def_prop_ro("quiet", &Sim::quiet)
      .def(
          "update",
          [](Sim &s, const nb::dict &changed, double t) {
            s.begin();
            for (auto [k, v] : changed) s.set(dref_index(nb::cast<std::string>(k).c_str()), nb::cast<float>(v));
            int n = s.end(t);
            nb::list events;
            for (int i = 0; i < n; i++) {
              const ThumpOut &ev = s.events()[i];
              events.append(nb::make_tuple(ev.amp, ev.hz, ev.tau_s, std::string(EFFECT_NAMES[ev.effect])));
            }
            return events;
          },
          "Apply changed values by name at time t (s); returns (amp, hz, tau_s, effect) thumps, "
          "hz 0 meaning the resonance")
      .def("snapshot",
           [](const Sim &s) {
             Params p;
             s.snapshot(p);
             nb::dict d;
             for (int i = 0; i < PARAM_COUNT; i++) d[PARAM_NAMES[i]] = p.v[i];
             return d;
           })
      .def_prop_ro("mute_reasons", [](const Sim &s) {
        static const char *const NAMES[] = {"offline", "paused", "replay", "crashed"};
        int r = s.mute_reasons();
        nb::list reasons;
        for (int i = 0; i < 4; i++)
          if (r & (1 << i)) reasons.append(NAMES[i]);
        return reasons;
      });
}
