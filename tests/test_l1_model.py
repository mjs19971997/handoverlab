# SPDX-License-Identifier: MIT
"""SSB-based L1 measurement model (``protocol.l1_model: ssb``): radio link monitoring and beam failure detection
sampled at the SSB occasions only (TS 38.331 ssb-periodicityServingCell; TS 38.133 8.1.2.2, 8.5.2.2), the reported
SS-SINR over the measurement period (TS 38.215 5.1.5; TS 38.133 Tables 9.2.5.2-1/-2) with its error stream, the
scanner view of every SSB, the wiring (defaults, shared radio, fallbacks) and validation."""
import dataclasses
import json

import numpy as np
import pytest

import handoverlab as hl
from handoverlab import requirements as req
from handoverlab.channel.extended import ExtendedSource
from handoverlab.channel.source import RadioSource
from handoverlab.config import ConfigError, ProtocolConfig
from handoverlab.engine.batch import EngineBatch
from handoverlab.engine.core import Engine, rlm_kernel
from handoverlab.engine.extended import ExtEngine
from handoverlab.seeds import _PURPOSE
from handoverlab.simulate import RADIO_PROTOCOL_KEYS, radio_key, run_shared

BEAMS = {"sectors": 3, "sector_az0_deg": 30.0, "n_ssb": 8, "panel": [8, 8], "tilt_deg": 102.0}
UMA = {"mobility.users": 10, "run.duration_s": 6.0, "run.warmup_s": 1.0}
SMOKE = {"mobility.users": 10, "run.duration_s": 8.0, "run.warmup_s": 1.0}
RULES = [{"rule": "a3", "name": "A3", "off_db": 3.0, "ttt_s": 0.256}]
SSB = {"protocol.l1_model": "ssb"}
WIN = {"protocol.rlm_filter": "window"}


def _over(base, extra, parts):
    ov = dict(extra)
    for p in parts:
        ov.update(p)
    return hl.builtin_scenario(base).with_overrides(ov)


def _sc(*parts):
    """Urban macro card, short (with beams when a part sets radio.beams)."""
    return _over("urban-macro-tr37885-4ghz", UMA, parts)


def _sm(*parts):
    """Smoke card, short (no beams)."""
    return _over("smoke", SMOKE, parts)


def _beams(**keys):
    return {"radio.beams": dict(BEAMS, **keys)}


_WORLDS = {}


def _world(sc, seed=4):
    """The world of ``sc``: built once per radio content (engine-only protocol keys aside) and seed; variants that
    differ only in engine-only protocol keys get a copy with their scenario, as for a shared-radio run."""
    d = sc.to_dict(full=True)
    d.pop("name", None)
    d["protocol"] = {k: d["protocol"][k] for k in RADIO_PROTOCOL_KEYS}
    key = (json.dumps(d, sort_keys=True), seed)
    if key not in _WORLDS:
        _WORLDS[key] = hl.build_world(sc, seed)
    return dataclasses.replace(_WORLDS[key], scenario=sc)


def _fps(scs, seed=4, rules=RULES):
    """(fingerprint, failures per minute) of every rule on every scenario, all on one radio stream."""
    out = run_shared([_world(sc, seed) for sc in scs], [rules] * len(scs), False)
    return [[(r.fingerprint, r.metrics["failures_pm"]) for r in rs] for rs in out]


def _chunks(w, n=200):
    return (ExtendedSource(w, n) if w.ext is not None else RadioSource(w, n)).chunks()


# ----------------------------------------------------------------------------- wiring
def test_defaults_hidden_and_engine_only():
    P = ProtocolConfig()
    assert P.l1_model == "step" and P.l1_sinr_error_db == 0.0
    d = _sc().to_dict()
    assert "l1_model" not in d["protocol"] and "l1_sinr_error_db" not in d["protocol"]
    on = _sc(SSB, {"protocol.l1_sinr_error_db": 1.82})
    assert on.to_dict()["protocol"]["l1_model"] == "ssb" and on.to_dict()["protocol"]["l1_sinr_error_db"] == 1.82
    # engine-only: the radio key (shared radio) does not see it
    assert "l1_model" not in RADIO_PROTOCOL_KEYS and "l1_sinr_error_db" not in RADIO_PROTOCOL_KEYS
    assert radio_key(on) == radio_key(_sc())
    assert _PURPOSE["l1"] == 179 and len(set(_PURPOSE.values())) == len(_PURPOSE)


def test_ssb_at_the_step_period_equals_the_step_model():
    # with T_SSB = step every step is an occasion, the windows and coefficients are those of the step model and the
    # reported SS-SINR changes nothing: identical event logs, with and without beams
    err = {"protocol.l1_sinr_error_db": 2.0}
    t10 = {"protocol.ssb_period_s": 0.01}
    a, b = _fps([_sm(t10), _sm(t10, SSB, err)])
    assert a == b
    bm = _beams(ssb_sinr="ssb", bfd_filter="window")
    a, b = _fps([_sc(t10, WIN, bm), _sc(t10, WIN, bm, SSB, err)])
    assert a == b


def test_ssb_occasions_change_the_run_and_repeat():
    bm = _beams(ssb_sinr="ssb", bfd_filter="window")
    base, on, again = _fps([_sc(WIN, bm), _sc(WIN, bm, SSB), _sc(WIN, bm, SSB)])
    assert on == again and on != base
    alone = hl.run_world(hl.build_world(_sc(WIN, bm, SSB), 4), RULES)        # = a separate run
    assert [(r.fingerprint, r.metrics["failures_pm"]) for r in alone] == on


def test_shared_radio_across_l1_models():
    scs = [_sm(), _sm(SSB, {"protocol.l1_sinr_error_db": 1.0}), _sm(SSB, WIN)]
    shared = run_shared([hl.build_world(sc, 5) for sc in scs], [RULES] * 3, "summary")
    for sc, got in zip(scs, shared):
        alone = hl.run_world(hl.build_world(sc, 5), RULES, "summary")
        assert [(r.fingerprint, r.metrics) for r in got] == [(r.fingerprint, r.metrics) for r in alone]
        assert got[0].timing["radio_shared"] == 3


def test_numba_kernel_and_batch_fall_back():
    w = _world(_sm(SSB))
    e = Engine(w, hl.make_rule(RULES[0]))
    e2 = Engine(w, hl.make_rule({"rule": "a3", "off_db": 2.0, "ttt_s": 0.16}))
    assert not EngineBatch.supported([e, e2])
    pytest.importorskip("numba")
    sc = _sm(SSB, {"run.backend": "numba"})
    assert rlm_kernel(Engine(_world(sc), hl.make_rule(RULES[0]))) is None
    assert rlm_kernel(Engine(_world(_sm({"run.backend": "numba"})), hl.make_rule(RULES[0]))) is not None
    rules = RULES + [{"rule": "a3", "name": "A3b", "off_db": 2.0, "ttt_s": 0.16}]
    a, b = ([(r.fingerprint, r.metrics["failures_pm"]) for r in hl.run_world(_world(x), rules)]
            for x in (sc, sc.with_overrides({"run.backend": "numpy"})))
    assert a == b


# ----------------------------------------------------------------------------- occasions, windows, coefficients
@pytest.mark.parametrize("t_ssb, n_ssb", [(0.005, 1), (0.01, 1), (0.02, 2), (0.04, 4), (0.16, 16)])
def test_occasion_grid(t_ssb, n_ssb):
    e = Engine(_world(_sm(SSB, {"protocol.ssb_period_s": t_ssb})), hl.make_rule(RULES[0]))
    assert e.n_ssb == n_ssb and e.t_occ == pytest.approx(n_ssb * 0.01)


@pytest.mark.parametrize("t_ssb, n_out, n_in, n_bfd", [(0.02, 10, 5, 5), (0.01, 20, 10, 5)])
def test_window_lengths_in_occasions(t_ssb, n_out, n_in, n_bfd):
    # TS 38.133 Table 8.1.2.2-1 (FR1): T_out = max(200, 10 T_SSB), T_in = max(100, 5 T_SSB); Table 8.5.2.2-1:
    # T_BFD = max(50, 5 T_SSB); the windows hold T_Evaluate / T_SSB samples
    over = {"protocol.ssb_period_s": t_ssb, "protocol.rlm_filter": "window"}
    e = Engine(_world(_sm(SSB, over)), hl.make_rule(RULES[0]))
    assert (e.wo.n[0], e.wi.n[0]) == (n_out, n_in)                            # qout_window_s 0.2, qin_window_s 0.1
    sc = _sc(SSB, over, {"protocol.rlm_eval": "ts38133"}, _beams(ssb_sinr="ssb", bfd_filter="window"))
    w = _world(sc)
    e = ExtEngine(w, hl.make_rule(RULES[0]))
    e._init(next(iter(_chunks(w))))
    assert set(e.wo.n) == {n_out} and set(e.wi.n) == {n_in} and set(e.bfd_win.n) == {n_bfd}
    T = req.rlm_evaluation_periods(t_ssb)
    assert (round(T[0] / t_ssb), round(T[1] / t_ssb), round(req.bfd_evaluation_period(t_ssb) / t_ssb)) == \
        (n_out, n_in, n_bfd)
    # the step model keeps one sample per 10 ms step
    e = ExtEngine(_world(_sc(over, _beams(ssb_sinr="ssb", bfd_filter="window"))), hl.make_rule(RULES[0]))
    assert e.n_bfd[0] == round(req.bfd_evaluation_period(t_ssb) / 0.01)


def test_exp_coefficients_per_occasion():
    e = Engine(_world(_sm(SSB)), hl.make_rule(RULES[0]))
    assert e.ao == 1.0 - np.exp(-0.02 / 0.2) and e.ai == 1.0 - np.exp(-0.02 / 0.1)
    w = _world(_sc(SSB, {"protocol.rlm_eval": "ts38133"}, _beams(ssb_sinr="ssb", bfd_filter="window")))
    e = ExtEngine(w, hl.make_rule(RULES[0]))
    e._init(next(iter(_chunks(w))))
    T = req.rlm_evaluation_periods(0.02)
    assert np.allclose(e.ao, 1.0 - np.exp(-0.02 / T[0]), rtol=1e-14) and np.allclose(e.ai, 1.0 - np.exp(-0.02 / T[1]),
                                                                                        rtol=1e-14)
    assert np.allclose(e.a_bfd, 1.0 - np.exp(-0.02 / req.bfd_evaluation_period(0.02)), rtol=1e-14)


def test_rlm_filter_moves_only_at_occasions():
    w = _world(_sm(SSB))
    e = Engine(w, hl.make_rule(RULES[0]))
    st = dict(prev=None, joined=set(), k=-1, n_occ=0, n_hold=0)
    o_step, o_attach = e.proc.step, e._attach

    def attach(u, cell, s, t=None):
        st["joined"].add(int(u))
        return o_attach(u, cell, s, t)

    def step(t):
        k = int(round(t / e.dt))
        if st["prev"] is not None and st["k"] == k - 1:
            qo0, qi0, con0 = st["prev"]
            ok = con0 & (e.state == 0)
            ok[list(st["joined"])] = False
            if k % 2 == 0:                                 # occasion: one exponential update with ao, ai
                assert np.array_equal(e.qo[ok], qo0[ok] + e.ao * (e.sl_now[ok] - qo0[ok]))
                assert np.array_equal(e.qi[ok], qi0[ok] + e.ai * (e.sl_now[ok] - qi0[ok]))
                st["n_occ"] += int(ok.sum())
            else:                                          # no SSB in the step: the qualities are held
                assert np.array_equal(e.qo[ok], qo0[ok]) and np.array_equal(e.qi[ok], qi0[ok])
                st["n_hold"] += int(ok.sum())
        st["prev"] = (e.qo.copy(), e.qi.copy(), e.state == 0)
        st["k"] = k
        st["joined"] = set()
        return o_step(t)

    e.proc.step, e._attach = step, attach
    for ch in _chunks(w):
        e.advance(ch)
    assert st["n_occ"] > 1000 and st["n_hold"] > 1000


# ----------------------------------------------------------------------------- reported SS-SINR
def _track_reported(e, check_ratio):
    """Hooks that keep every user's (desired, noise + interference) of the occasions since its last join and check
    rep_sinr_db against the ratio of their means over the last measurement period, by hand."""
    hist = {u: [] for u in range(e.U)}
    st = dict(n=0, occ=False)
    o_collect, o_attach, o_step = e._l1_collect, e._attach, e.proc.step

    def collect(des, ni):
        st["occ"] = True
        st["last"] = (des.copy(), ni.copy())
        for u in np.nonzero(e.state == 0)[0]:
            hist[u].append((des[u], ni[u]))
        return o_collect(des, ni)

    def attach(u, cell, s, t=None):
        hist[int(u)] = []
        return o_attach(u, cell, s, t)

    def step(t):
        rep = e.rep_sinr_db
        for u in range(e.U):
            h = hist[u][-int(e.n_rep_c[e.serv[u]]):]
            if e.state[u] != 0 or not h:
                assert np.isnan(rep[u])
                continue
            want = 10 * np.log10(np.mean([a for a, _ in h]) / np.mean([b for _, b in h]))
            assert rep[u] == pytest.approx(want, rel=1e-9, abs=1e-9)
            st["n"] += 1
        if st["occ"]:
            check_ratio(*st["last"])
        st["occ"] = False
        return o_step(t)

    e._l1_collect, e._attach, e.proc.step = collect, attach, step
    return st, hist


def test_reported_sinr_by_hand_without_beams():
    w = _world(_sm(SSB))
    e = Engine(w, hl.make_rule(RULES[0]), "full")
    assert int(e.n_rep_c[0]) == 10                     # FR1: max(200 ms, 5 x 20 ms) / 20 ms
    con = []

    def ratio(des, ni):                                # the link-monitoring SINR of the step
        c = e.state == 0
        assert np.allclose(des[c] / ni[c], e.sl_now[c], rtol=1e-12, atol=0)
        con.append(int(c.sum()))

    st, _ = _track_reported(e, ratio)
    for ch in _chunks(w):
        e.advance(ch)
    e.finish()
    assert st["n"] > 3000 and sum(con) > 1000
    assert sum(1 for r in e.trace_log if r[2] in ("attach", "reestablish")) > 0      # restarts were exercised


def test_reported_sinr_with_beams_and_the_scanner_view():
    sc = _sc(SSB, _beams(ssb_sinr="ssb", ssb_overlap=0.7))
    w = _world(sc, 6)
    e = ExtEngine(w, hl.make_rule(RULES[0]))
    seen = dict(scan=0, ratio=0)
    o_bs = e._beam_step

    def beam_step(i, ch, t, ssb_q, ilm, ln, totc):
        hb = (e.state == 0) & e.has_b[e.serv]
        if e._occ:                                     # the collected pair is the serving beam's SSB
            des, ni = st["last"]
            assert np.allclose(des[hb] / ni[hb], ssb_q[hb], rtol=1e-12, atol=0)
            seen["ratio"] += 1
        if i % 7 == 0:                                 # scanner view at the serving cell and beam = the engine's
            allv = e.ssb_sinr_all_db(i, ch)
            u = np.nonzero(hb)[0]
            got = allv[u, e.serv[u], e.sb[u]]
            assert np.allclose(got, 10 * np.log10(ssb_q[u]), rtol=1e-9, atol=1e-9)
            rsrp = e.ssb_rsrp_all_dbm(i, ch)
            assert rsrp.shape == allv.shape and np.isfinite(rsrp).all()
            assert np.allclose(10 * np.log10(e._beam_power(i, ch, u, e.serv[u], e.sb[u])),
                               rsrp[u, e.serv[u], e.sb[u]] + e.ext.re_off[e.serv[u]], rtol=0, atol=1e-9)
            seen["scan"] += len(u)
        return o_bs(i, ch, t, ssb_q, ilm, ln, totc)

    st, _ = _track_reported(e, lambda des, ni: None)
    e._beam_step = beam_step
    for ch in _chunks(w):
        e.advance(ch)
    assert st["n"] > 2000 and seen["scan"] > 200 and seen["ratio"] > 100


def test_reported_period_fr2():
    # TS 38.133 Table 9.2.5.2-2: max(400 ms, ceil(M Kp K_layer1) T_SMTC), M = 24 (power class 3): 480 ms at 20 ms
    assert req.intra_meas_period(28.0, 0.02) == pytest.approx(0.48)
    assert req.intra_meas_period(3.5, 0.02) == pytest.approx(0.2) and req.intra_meas_period(3.5, 0.08) == 0.4


def test_error_stream_rule_independent_and_deterministic():
    sigma = 1.82
    sc = _sm(SSB, {"protocol.l1_sinr_error_db": sigma})
    specs = [RULES[0], {"rule": "a3", "off_db": 1.0, "ttt_s": 0.04}, {"rule": "cho", "o_exec_db": 2.0}]

    def run(scenario, spec):
        w = _world(scenario)
        e = Engine(w, hl.make_rule(spec))
        zs, reps = [], []
        o_step = e.proc.step

        def step(t):
            k = int(round(t / e.dt))
            zs.append((k, e.l1_z[e.l1_groups[0]].copy()))
            reps.append(e.rep_sinr_db)
            return o_step(t)

        e.proc.step = step
        for ch in _chunks(w):
            e.advance(ch)
        return zs, reps, e

    z0, rep0, e0 = run(sc, specs[0])
    assert e0.l1_groups == [20]                        # 200 ms on the 10 ms grid
    for spec in specs[1:]:                             # every rule sees the same draws
        z1, _, _ = run(sc, spec)
        assert all(a[0] == b[0] and np.array_equal(a[1], b[1]) for a, b in zip(z0, z1))
    z1, rep1, _ = run(sc, specs[0])                    # deterministic
    assert all(np.array_equal(a[1], b[1]) for a, b in zip(z0, z1))
    assert all(np.array_equal(a, b, equal_nan=True) for a, b in zip(rep0, rep1))
    for (k, z), (k2, zp) in zip(z0[1:], z0):          # a new draw exactly at the period boundaries
        assert (k % 20 == 0) == (not np.array_equal(z, zp))
    _, rep_n, _ = run(sc.with_overrides({"protocol.l1_sinr_error_db": 0.0}), specs[0])
    for (k, z), a, b in zip(z0, rep0, rep_n):          # the error is sigma times the draw of the period
        m = ~np.isnan(b)
        assert np.array_equal(m, ~np.isnan(a)) and np.allclose(a[m] - b[m], sigma * z[m], rtol=0, atol=1e-9)
    # the error touches nothing else
    a, b = _fps([sc, sc.with_overrides({"protocol.l1_sinr_error_db": 0.0})])
    assert a == b


def test_step_model_has_no_reported_value():
    e = Engine(_world(_sm()), hl.make_rule(RULES[0]))
    assert e.rep_sinr_db is None and e.n_ssb == 1 and e.t_occ == 0.01


# ----------------------------------------------------------------------------- validation
@pytest.mark.parametrize("over, word", [
    ({"protocol.l1_model": "slot"}, "l1_model"),
    ({"protocol.l1_model": "ssb", "protocol.ssb_period_s": 0.03}, "ssb_period_s"),
    ({"protocol.l1_model": "ssb", "protocol.ssb_period_s": 0.005, "protocol.step_s": 0.004}, "multiple"),
    ({"protocol.l1_sinr_error_db": 1.0}, "l1_sinr_error_db"),
    ({"protocol.l1_model": "ssb", "protocol.l1_sinr_error_db": -1.0}, "l1_sinr_error_db"),
    ({"protocol.l1_model": "ssb", "radio.fast_fading": "tdl-c"}, "l1_model"),
    ({"protocol.l1_model": "ssb", "protocol.ns3_oos_rx": 200.0}, "l1_model"),
])
def test_validation(over, word):
    with pytest.raises(ConfigError, match=word):
        hl.builtin_scenario("smoke").with_overrides(over)
