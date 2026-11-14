# SPDX-License-Identifier: MIT
"""Three options, all off by default: the per-cell SSB index-to-beam map of the SS-SINR interference
(``radio.beams.ssb_index_map``), the transmitter error term (``radio.tx_evm_pct``, TS 38.104 6.5.2.2, Table
6.5.2.2-1) and the handheld UE element pattern (``radio.ue_pattern``, TR 38.901 clause 7.3, Table 7.3-2): defaults,
the radio key, the direction of their effect, reproducibility, compiled paths and validation."""
import json
import math

import numpy as np
import pytest

import handoverlab as hl
from handoverlab.channel.antenna import (HH_ELEMENTS, _to_lcs, handheld_element_gain_db, handheld_gains_db,
                                         handheld_ue_gain_db)
from handoverlab.channel.extended import ExtendedSource
from handoverlab.channel.source import RadioSource
from handoverlab.config import BeamConfig, ConfigError, RadioConfig
from handoverlab.engine.batch import EngineBatch
from handoverlab.engine.core import Engine, rlm_kernel
from handoverlab.engine.extended import ExtEngine
from handoverlab.seeds import _PURPOSE, streams
from handoverlab.simulate import ENGINE_BEAM_KEYS, ENGINE_RADIO_KEYS, radio_key, run_shared

BEAMS = {"sectors": 3, "sector_az0_deg": 30.0, "n_ssb": 8, "panel": [8, 8], "tilt_deg": 102.0}
UMA = {"mobility.users": 10, "run.duration_s": 6.0, "run.warmup_s": 1.0}
SMOKE = {"mobility.users": 10, "run.duration_s": 8.0, "run.warmup_s": 1.0}
RULES = [{"rule": "a3", "name": "A3", "off_db": 3.0, "ttt_s": 0.256}]
EVM = {"radio.tx_evm_pct": 3.5}
HAND = {"radio.ue_gain_db": 0.0, "radio.ue_pattern": "tr38901_handheld"}
CAP_DB = -20.0 * math.log10(0.035)                     # 29.12 dB


def _over(base, extra, parts):
    ov = dict(extra)
    for p in parts:
        ov.update(p)
    return hl.builtin_scenario(base).with_overrides(ov)


def _sc(*parts):
    """Urban macro card at 4 GHz, short (with beams when a part sets radio.beams)."""
    return _over("urban-macro-tr37885-4ghz", UMA, parts)


def _sm(*parts):
    """Smoke card, short (no beams)."""
    return _over("smoke", SMOKE, parts)


def _beams(**keys):
    return {"radio.beams": dict(BEAMS, **keys)}


SSB = _beams(ssb_sinr="ssb")
RND = _beams(ssb_sinr="ssb", ssb_index_map="random")


def _view(results):
    return [(r.fingerprint, json.dumps(r.metrics, sort_keys=True)) for r in results]


def _chunks(w, n=200):
    return (ExtendedSource(w, n) if w.ext is not None else RadioSource(w, n)).chunks()


def _sl_db(sc, seed=4, engine=None):
    """The link-monitoring SINR [dB] of every connected user at every step (``sl_now``), the engine and the
    reported SS-SINR values seen (with protocol.l1_model ssb)."""
    w = hl.build_world(sc, seed)
    cls = engine or (ExtEngine if w.ext is not None else Engine)
    e = cls(w, hl.make_rule(RULES[0]))
    out, rep = [], []
    o_step = e.proc.step

    def step(t):
        c = e.state == 0
        out.append(10.0 * np.log10(e.sl_now[c]))
        if e.rep_sinr_db is not None:
            r = e.rep_sinr_db
            rep.append(r[~np.isnan(r)])
        return o_step(t)

    e.proc.step = step
    for ch in _chunks(w):
        e.advance(ch)
    e.finish()
    return np.concatenate(out), e, (np.concatenate(rep) if rep else None)


# ----------------------------------------------------------------------------- wiring
def test_defaults_hidden_and_keys():
    assert BeamConfig().ssb_index_map == "same"
    R = RadioConfig()
    assert R.tx_evm_pct == 0.0 and R.ue_pattern == "none"
    d = _sc(SSB).to_dict()
    assert "tx_evm_pct" not in d["radio"] and "ue_pattern" not in d["radio"]
    assert "ssb_index_map" not in d["radio"]["beams"]
    on = _sc(RND, EVM).to_dict()
    assert on["radio"]["tx_evm_pct"] == 3.5 and on["radio"]["beams"]["ssb_index_map"] == "random"
    assert _sc(HAND).to_dict()["radio"]["ue_pattern"] == "tr38901_handheld"
    # explicit defaults are the same scenario
    assert _sc(SSB, _beams(ssb_sinr="ssb", ssb_index_map="same"), {"radio.tx_evm_pct": 0.0,
                                                                     "radio.ue_pattern": "none"}) == _sc(SSB)
    assert "ssb_index_map" in ENGINE_BEAM_KEYS and ENGINE_RADIO_KEYS == ("tx_evm_pct",)
    assert _PURPOSE["ssb_map"] == 181 and _PURPOSE["handheld"] == 191
    assert len(set(_PURPOSE.values())) == len(_PURPOSE)


def test_radio_key_engine_only_for_c1_c2_not_c4():
    assert radio_key(_sc(SSB, EVM)) == radio_key(_sc(SSB)) == radio_key(_sc(RND)) == radio_key(_sc(RND, EVM))
    assert radio_key(_sm(EVM)) == radio_key(_sm())
    assert radio_key(_sc(HAND)) != radio_key(_sc({"radio.ue_gain_db": 0.0}))


def test_shared_radio_across_engine_only_options():
    scs = [_sc(SSB), _sc(RND), _sc(SSB, EVM), _sc(RND, EVM)]
    shared = run_shared([hl.build_world(sc, 3) for sc in scs], [RULES] * 4, "summary")
    views = [_view(got) for got in shared]
    for sc, got in zip(scs, shared):
        assert _view(got) == _view(hl.run_world(hl.build_world(sc, 3), RULES, "summary"))
        assert got[0].timing["radio_shared"] == 4
    assert views[2] != views[0] and views[3] != views[1]             # the error term changes the data SINR


def test_explicit_defaults_bit_identical():
    for a, b in ((_sc(SSB), _sc(_beams(ssb_sinr="ssb", ssb_index_map="same"))),
                 (_sm(), _sm({"radio.tx_evm_pct": 0.0})),
                 (_sc(SSB), _sc(SSB, {"radio.tx_evm_pct": 0.0, "radio.ue_pattern": "none"}))):
        assert _view(hl.run_world(hl.build_world(a, 2), RULES)) == _view(hl.run_world(hl.build_world(b, 2), RULES))


# ----------------------------------------------------------------------------- C1: SSB index map
def test_random_map_is_a_permutation_per_cell_from_its_stream():
    w = hl.build_world(_sc(RND), 4)
    e = ExtEngine(w, hl.make_rule(RULES[0]))
    rng = streams(4, "ssb_map", 1)[0]
    for c in range(e.M):
        assert np.array_equal(e.ssb_map[c], rng.permutation(8))
        assert np.array_equal(e.ssb_map[c, e.ssb_inv[c]], np.arange(8))
    assert ExtEngine(hl.build_world(_sc(SSB), 4), hl.make_rule(RULES[0])).ssb_map is None


def test_random_map_raises_the_ss_sinr_and_repeats():
    same, _, _ = _sl_db(_sc(SSB))
    rnd, e, _ = _sl_db(_sc(RND))
    again, _, _ = _sl_db(_sc(RND))
    assert np.array_equal(rnd, again)
    # the same-index beams of the neighbours point the same way as the serving beam: a random index map lowers the
    # interference on the SSS on average
    assert rnd.mean() > same.mean() + 0.2                           # 18.7 -> 19.3 dB here
    assert len(rnd) > 5000


def test_scanner_view_equals_the_engine_with_random_map_and_evm():
    sc = _sc(_beams(ssb_sinr="ssb", ssb_overlap=0.7, ssb_index_map="random"), EVM)
    w = hl.build_world(sc, 6)
    e = ExtEngine(w, hl.make_rule(RULES[0]))
    seen = dict(n=0)
    o_bs = e._beam_step

    def beam_step(i, ch, t, ssb_q, ilm, ln, totc):
        if i % 7 == 0:
            hb = (e.state == 0) & e.has_b[e.serv]
            u = np.nonzero(hb)[0]
            got = e.ssb_sinr_all_db(i, ch)[u, e.serv[u], e.sb[u]]
            assert np.allclose(got, 10 * np.log10(ssb_q[u]), rtol=1e-9, atol=1e-9)
            seen["n"] += len(u)
        return o_bs(i, ch, t, ssb_q, ilm, ln, totc)

    e._beam_step = beam_step
    for ch in _chunks(w):
        e.advance(ch)
    assert seen["n"] > 200


# ----------------------------------------------------------------------------- C2: transmitter EVM
def test_evm_caps_the_sinr_without_beams():
    plain, _, _ = _sl_db(_sm())
    evm, e, _ = _sl_db(_sm(EVM))
    assert e.evm2 == pytest.approx(0.035 ** 2)
    assert plain.max() > CAP_DB + 3.0                  # the plain SINR goes above the floor ...
    assert evm.max() <= CAP_DB + 1e-9                  # ... the one with the error term never does
    assert evm.max() > CAP_DB - 3.0
    m0 = hl.run_world(hl.build_world(_sm(), 2), RULES)[0].metrics
    m1 = hl.run_world(hl.build_world(_sm(EVM), 2), RULES)[0].metrics
    assert m1["sinr_db"] < m0["sinr_db"]


def test_evm_caps_the_ss_sinr_the_reported_value_and_the_scanner():
    on = _sc(SSB, EVM, {"protocol.l1_model": "ssb"})
    sl, e, rep = _sl_db(on)
    sl0, _, rep0 = _sl_db(_sc(SSB, {"protocol.l1_model": "ssb"}))
    assert sl.max() <= CAP_DB + 1e-9 and rep.max() <= CAP_DB + 1e-9
    assert sl0.max() > CAP_DB and rep0.max() > CAP_DB
    assert rep.mean() < rep0.mean()


def test_evm_falls_back_from_kernel_and_batch():
    w = hl.build_world(_sm(EVM), 4)
    e = Engine(w, hl.make_rule(RULES[0]))
    e2 = Engine(w, hl.make_rule({"rule": "a3", "off_db": 2.0, "ttt_s": 0.16}))
    assert not EngineBatch.supported([e, e2])
    pytest.importorskip("numba")
    sc = _sm(EVM, {"run.backend": "numba"})
    assert rlm_kernel(Engine(hl.build_world(sc, 4), hl.make_rule(RULES[0]))) is None
    rules = RULES + [{"rule": "a3", "name": "A3b", "off_db": 2.0, "ttt_s": 0.16}]
    a = _view(hl.run_world(hl.build_world(sc, 4), rules))
    b = _view(hl.run_world(hl.build_world(sc.with_overrides({"run.backend": "numpy"}), 4), rules))
    assert a == b


# ----------------------------------------------------------------------------- C4: handheld UE pattern
def test_handheld_element_and_device_gains():
    assert float(handheld_element_gain_db(90.0, 0.0)) == pytest.approx(5.3)          # Table 7.3-2 G_E,max
    assert float(handheld_element_gain_db(90.0, 180.0)) == pytest.approx(5.3 - 22.5)  # A_max
    assert float(handheld_element_gain_db(90.0, 62.5)) == pytest.approx(5.3 - 3.0)    # 3 dB at phi_3dB / 2
    assert float(handheld_element_gain_db(90.0 + 62.5, 0.0)) == pytest.approx(5.3 - 3.0)
    # elements 4 and 8 point along +x' and -x' of the device; beta = 45 deg tilts +x' down by 45 deg
    c = math.cos(math.radians(45.0))
    assert np.allclose(handheld_gains_db(c, 0.0, -c, 0.0), [5.3, 5.3 - 22.5])
    assert np.allclose(handheld_gains_db(-c, 0.0, c, 0.0), [5.3 - 22.5, 5.3])
    assert HH_ELEMENTS == ((0.0, 0.0, 90.0), (180.0, 0.0, 90.0))
    rng = np.random.default_rng(1)
    v = rng.standard_normal((50000, 3))
    a = rng.uniform(0.0, 360.0, 50000)
    g = handheld_gains_db(v[:, 0], v[:, 1], v[:, 2], a)
    assert g.min() >= 5.3 - 22.5 - 1e-9 and g.max() <= 5.3 + 1e-9
    gu = handheld_ue_gain_db(v[:, 0], v[:, 1], v[:, 2], a)
    assert gu.min() >= 5.3 - 22.5 and gu.max() < 5.3
    assert np.allclose(gu, 10 * np.log10(np.mean(10 ** (g / 10), axis=-1)))
    # over all orientations and directions the two-element mean is below the element peak (about 0 dBi)
    mean_db = 10 * np.log10(np.mean(10 ** (gu / 10)))
    assert -1.0 < mean_db < 1.0 < 5.3


def test_rotation_matches_eq_7_1_7_and_7_1_8():
    from handoverlab.verify.calibration import gcs_to_lcs_deg
    rng = np.random.default_rng(3)
    th, ph = rng.uniform(1.0, 179.0, 200), rng.uniform(-180.0, 180.0, 200)
    al, be = rng.uniform(0.0, 360.0, 200), rng.uniform(-60.0, 60.0, 200)
    t, p = np.radians(th), np.radians(ph)
    x, y, z = _to_lcs(np.sin(t) * np.cos(p), np.sin(t) * np.sin(p), np.cos(t), al, be, 0.0)
    for k in range(200):
        tl, pl = gcs_to_lcs_deg(th[k], ph[k], al[k], be[k])
        assert math.degrees(math.acos(z[k])) == pytest.approx(float(tl), abs=1e-9)
        assert math.degrees(math.atan2(y[k], x[k])) == pytest.approx(float(pl), abs=1e-9)


def test_handheld_gain_enters_every_link_as_site_gain():
    base = _sc({"radio.ue_gain_db": 0.0})
    on = _sc(HAND)
    w0, w1 = hl.build_world(base, 4), hl.build_world(on, 4)
    s0, s1 = RadioSource(w0, 400), RadioSource(w1, 400)
    alpha = streams(4, "handheld", 1)[0].uniform(0.0, 360.0, w1.x.shape[1])
    assert np.array_equal(s1.ue_alpha, alpha) and s0.ue_alpha is None
    mp = s1.mp
    for (k0, n, r0), (k1, n1, r1) in zip(s0.raw_chunks(), s1.raw_chunks()):
        d = r1 - r0
        assert d.min() >= 5.3 - 22.5 - 1e-6 and d.max() <= 5.3
        assert np.allclose(d, d[(np.arange(n) // mp) * mp], atol=1e-9)              # held over the L1 period
        x, y = w1.x[k0:k0 + n:mp], w1.y[k0:k0 + n:mp]
        dx, dy = w1.radio_map.layout.offsets(x, y)
        want = handheld_ue_gain_db(-dx, -dy, on.radio.bs_height_m - on.radio.ue_height_m, alpha[None, :, None])
        assert np.allclose(d[::mp], want, atol=1e-9)
        assert 5.3 > d.mean() > -3.0
    # the received powers of the measurements follow: L1 values differ, the run changes, the run repeats
    a = _view(hl.run_world(hl.build_world(on, 4), RULES))
    assert a == _view(hl.run_world(hl.build_world(on, 4), RULES))
    assert a != _view(hl.run_world(hl.build_world(base, 4), RULES))


def test_handheld_with_beams_ssb_sinr_and_site_gains():
    on, off = _sc(SSB, HAND), _sc(SSB, {"radio.ue_gain_db": 0.0})
    w1, w0 = hl.build_world(on, 5), hl.build_world(off, 5)
    for c0, c1 in zip(ExtendedSource(w0, 200).chunks(), ExtendedSource(w1, 200).chunks()):
        d = c1.site_db - c0.site_db                                     # (n, U, S): the UE gain per site
        assert d.min() >= 5.3 - 22.5 - 1e-6 and d.max() <= 5.3
        assert np.allclose(c1.bg, c0.bg)                                # the beam gains do not change
        assert not np.allclose(c1.l1, c0.l1)
        break
    a = _view(hl.run_world(w1, RULES))
    assert a != _view(hl.run_world(w0, RULES))


@pytest.mark.parametrize("backend", ["numpy", "numba"])
def test_handheld_with_per_ray_and_compiled_paths(backend):
    if backend == "numba":
        pytest.importorskip("numba")
    pr = _beams(ssb_sinr="ssb", angular_spread="per_ray")
    small = {"mobility.users": 4, "run.duration_s": 3.0}
    sc = _sc(pr, HAND, small, {"run.backend": backend})
    got = _view(hl.run_world(hl.build_world(sc, 7), RULES))
    ref = _view(hl.run_world(hl.build_world(sc.with_overrides({"run.backend": "numpy"}), 7), RULES))
    assert got == ref
    off = _view(hl.run_world(hl.build_world(_sc(pr, {"radio.ue_gain_db": 0.0}, small), 7), RULES))
    assert got != off


# ----------------------------------------------------------------------------- validation
@pytest.mark.parametrize("base, over, word", [
    ("smoke", {"radio.tx_evm_pct": -1.0}, "tx_evm_pct"),
    ("smoke", {"radio.tx_evm_pct": 18.0}, "tx_evm_pct"),
    ("smoke", {"radio.ue_pattern": "phone"}, "ue_pattern"),
    ("urban-macro-tr37885-4ghz", {"radio.ue_pattern": "tr38901_handheld"}, "ue_gain_db"),
    ("urban-macro-tr37885-4ghz", {"radio.ue_gain_db": 0.0, "radio.ue_pattern": "tr38901_handheld",
                                  "radio.beams": dict(BEAMS, ue_panels=2)}, "ue_pattern"),
    ("ntn-leo600-2ghz", {"radio.ue_pattern": "tr38901_handheld"}, "ue_pattern"),
    ("urban-macro-tr37885-4ghz", {"radio.beams": dict(BEAMS, ssb_index_map="shuffled")}, "ssb_index_map"),
    ("urban-macro-tr37885-4ghz", {"radio.beams": dict(BEAMS, ssb_index_map="random")}, "ssb_index_map"),
    ("urban-macro-tr37885-4ghz", {"radio.beams": dict(BEAMS, ssb_sinr="ssb", ssb_overlap=0.0,
                                                      ssb_index_map="random")}, "ssb_index_map"),
    ("urban-macro-tr37885-4ghz", {"radio.beams": dict(BEAMS, n_ssb=1, ssb_sinr="ssb",
                                                      ssb_index_map="random")}, "ssb_index_map"),
])
def test_validation(base, over, word):
    with pytest.raises(ConfigError, match=word):
        hl.builtin_scenario(base).with_overrides(over)


def test_evm_refused_with_dual_connectivity():
    d = {"name": "dc-test",
         "layout": {"kind": "highway", "lanes": 1, "road_length_m": 1600.0, "sites": [[0.0, 80.0]]},
         "radio": {"carrier_ghz": 3.5, "bandwidth_mhz": 20.0, "tx_power_dbm": 46.0, "bs_height_m": 25.0,
                   "pathloss": "uma", "bs_gain_db": 15.0, "time_var_db": 0.0, "map_res_m": 4.0,
                   "layers": [{"name": "fr2", "carrier_ghz": 28.0, "bandwidth_mhz": 100.0, "scs_khz": 120.0,
                               "tx_power_dbm": 30.0, "bs_height_m": 10.0, "pathloss": "umi_street_canyon",
                               "bs_gain_db": 20.0, "sites": [[-600.0, 15.0], [600.0, 15.0]]}]},
         "protocol": {"dc": {"scg_layer": "fr2"}},
         "mobility": {"users": 2}}
    sc = hl.Scenario.from_dict(d)
    with pytest.raises(ConfigError, match="tx_evm_pct"):
        sc.with_overrides(EVM)
