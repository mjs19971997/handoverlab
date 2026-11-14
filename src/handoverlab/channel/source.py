# SPDX-License-Identifier: MIT
"""Received powers and L1 samples of a run, produced chunk by chunk.

:class:`RadioSource` turns trajectories into received powers:

* street grid: lookup of the place-tied radio map;
* open area: path loss with a LOS state that is an AR(1) process along each
  user's own path (nothing repeatable by place; with ``los_process``
  "poisson_lines" a variable redrawn at random points), plus the place-tied
  shadowing field if any;
* plus, if ``place_share < 1``, a shadowing process along each user's path;
* plus a time-varying component (moving blockers), an AR(1) process updated
  once per L1 period.

It also draws the noisy L1 samples that feed the measurement filter.  Every
random number of the radio part comes from here, so all rules run on the same
world see identical samples.

Antenna abstraction: each site forms a beam of gain ``bs_gain_db`` towards the
user it serves and towards a user that measures it.  A site that serves other
users interferes with the mean gain of its data beams (``isolation`` times the
peak gain) scaled by its load.  No beam management and no fast fading.
"""
from __future__ import annotations

from typing import Iterator

import numpy as np
from scipy.signal import lfilter
from scipy.special import ndtri

from ..seeds import streams
from .pathloss import (is_3gpp, los_args, los_shadow_sd, mix_db, o2i_building_loss, p_los, path_loss,
                       radio_kwargs, soft_los_power_weight, uma_effective_height)

LN10_10 = np.log(10.0) / 10.0


class Chunk:
    """Radio samples of the consecutive steps ``k0 .. k0 + n - 1``.

    ``rsrp`` (n, U, M) received power [dBm]; ``lin`` the same in mW; ``l1`` the
    noisy L1 samples at the measurement instants (steps with ``k % mp == 0``).
    With fast fading (since 2.2.0) ``rsrp`` contains the mean fading gain over the
    band of the hypothetical PDCCH and ``fad`` (n, U, M, F) the gain at each of the
    F frequencies relative to that mean (the first ``n_rlm`` points span the PDCCH
    band, the others the carrier); otherwise ``fad`` is None.
    """
    __slots__ = ("k0", "n", "rsrp", "lin", "l1", "mp", "fad", "n_rlm")

    def __init__(self, k0, n, rsrp, lin, l1, mp, fad=None, n_rlm=0):
        self.k0, self.n, self.rsrp, self.lin, self.l1, self.mp = k0, n, rsrp, lin, l1, mp
        self.fad, self.n_rlm = fad, n_rlm

    @classmethod
    def from_rsrp(cls, k0: int, rsrp: np.ndarray, mp: int, l1: np.ndarray = None) -> "Chunk":
        """Chunk from given received powers (used by tests and custom radio sources)."""
        rsrp = np.asarray(rsrp, dtype=float)
        if l1 is None:
            l1 = rsrp[::mp].copy()
        return cls(k0, rsrp.shape[0], rsrp, np.exp(rsrp * LN10_10), l1, mp)


def _ar1(w, r, z):
    """Unit-variance AR(1) along axis 0 with coefficient ``r`` and previous value ``z``."""
    y, _ = lfilter([np.sqrt(1.0 - r * r)], [1.0, -r], w, axis=0, zi=(r * z)[None])
    return y


class RadioSource:
    """Received power of every site at every user and step."""

    def __init__(self, world, chunk_steps: int = 1000, layer=None):
        sc = world.scenario
        self.rmap = world.radio_map if layer is None else layer.rmap
        self.X, self.Y, self.V = world.x, world.y, world.speed
        self.S, self.U = self.X.shape
        self.M = self.rmap.layout.n_sites
        self.R = R = sc.radio if layer is None else layer.radio
        sub = 0 if layer is None else layer.sub
        dt = sc.protocol.step_s
        self.mp = max(1, int(round(sc.protocol.l1_period_s / dt)))
        self.chunk = max(self.mp, (chunk_steps // self.mp) * self.mp)   # whole L1 periods per chunk
        self.rng_t, self.rng_o, self.rng_m, self.rng_l = streams(world.seed, "radio", 4, sub)
        self.r_t = float(np.exp(-self.mp * dt / R.time_var_tau_s))     # per L1 period
        self.zt = self.rng_t.standard_normal((self.U, self.M))         # stationary start
        self.own = R.place_share < 1.0
        self.r_o = np.exp(-self.V * dt / R.shadow_decorr_m)            # per user and step
        self.zo = self.rng_o.standard_normal((self.U, self.M)) if self.own else None
        self.open = not self.rmap.is_grid
        if self.open:
            self.r_l = np.exp(-self.V * dt / R.los_corr_m)
            self.zl = self.rng_l.standard_normal((self.U, self.M))
        # redraws of the Poisson-line LOS process along the users' paths (since 2.9.0; a stream of its own)
        self.rng_j = None
        if self.open and getattr(R, "los_process", "gaussian") == "poisson_lines":
            self.rng_j = streams(world.seed, "los", 2, sub)[1]
        # UMa C'(h_UT) with channel_detail "3gpp" (since 2.1.0), SMa heights and vegetation (since 2.3.0)
        self.los_kw = los_args(R)
        self.he_u = None
        if self.open and is_3gpp(R) and R.pathloss == "uma" and R.ue_height_m >= 13.0:
            # effective environment height of every user-site link (TR 38.901 Table 7.4.1-1 note 1): two uniform
            # variables per link, drawn once, compared with 1 / (1 + C(d2D, h_UT)) at the current distance
            rng_he = streams(world.seed, "radio", 5, sub)[4]
            self.he_u = (rng_he.random((self.U, self.M)), rng_he.random((self.U, self.M)))
        self.p0 = R.tx_power_dbm + R.bs_gain_db + R.ue_gain_db
        self.fading = None
        if getattr(R, "fast_fading", None):             # TDL fast fading (since 2.2.0; own stream)
            from .extended import default_scs_khz, n_rb
            from .fading import C0, TdlFading, frequencies
            scs = R.scs_khz or default_scs_khz(R.carrier_ghz)
            f_rlm, f_data = frequencies(R.bandwidth_mhz, scs, n_rb(R.bandwidth_mhz, scs, R.carrier_ghz))
            self.n_rlm = len(f_rlm)
            fd = self.V * (R.carrier_ghz * 1e9 / C0)                # maximum Doppler shift per user [Hz]
            self.fading = TdlFading(streams(world.seed, "fading", 1, sub)[0], self.U, self.M, R.fast_fading,
                                    R.delay_spread_ns * 1e-9, np.concatenate([f_rlm, f_data]), dt, fd, R.fading_k_db)
        # keep the LOS power weight of every chunk in ``chunk_los`` (n, U, M), set by the beam model (since 2.10.0)
        self.keep_los = False
        self.blockage = None                            # blockage model A (radio.blockage, since 2.10.0; own stream)
        if getattr(R, "blockage", None) == "a":
            from .blockage import BlockageA
            self.H = world.heading
            self.blockage = BlockageA(streams(world.seed, "blockage", 1)[0], self.U, R, self.V, dt,
                                      getattr(world, "indoor", None), getattr(sc.run, "backend", "numpy"))
        self.chunk_los = None
        # per-ray beam gains (radio.beams.angular_spread "per_ray"): the blocker state of every chunk at the L1
        # instants goes to ``chunk_blk`` and the site gains get no blockage factor (each cluster is attenuated)
        self.per_ray = False
        self.chunk_blk = None
        self.pen = 0.0                                  # per-user penetration gain [dB] (for raw_chunks)
        indoor = getattr(world, "indoor", None)         # users inside buildings (since 2.3.0)
        pen = None
        if R.penetration_db or R.penetration_sd_db:     # per-user loss on all links (own stream)
            rng = streams(world.seed, "penetration", 1)[0]
            pen = (R.penetration_db + R.penetration_sd_db * rng.standard_normal(self.U))[:, None]
            if indoor is not None:                      # no car around an indoor user
                pen = np.where(indoor[:, None], 0.0, pen)
        if indoor is not None:                          # O2I building penetration loss (own stream, since 2.3.0)
            o2i = o2i_building_loss(streams(world.seed, "o2i", 1)[0], indoor, R)[:, None]
            pen = o2i if pen is None else pen + o2i
        if pen is not None:
            self.p0 = self.p0 - pen
            self.pen = -pen
        # handheld UE element pattern (radio.ue_pattern, off by default): the bearing Omega_UT,alpha of every user's
        # device, drawn once (stream "handheld", the same for every layer: one device per user)
        self.ue_alpha = None
        if getattr(R, "ue_pattern", "none") == "tr38901_handheld":
            self.ue_alpha = streams(world.seed, "handheld", 1)[0].uniform(0.0, 360.0, self.U)

    def _ar1_users(self, rng, r_u, z, n):
        """AR(1) along time with one coefficient per user -> (n, U, M)."""
        out = np.empty((n, self.U, self.M))
        for u in range(self.U):
            out[:, u, :] = _ar1(rng.standard_normal((n, self.M)), r_u[u], z[u])
        return out

    def _los_users(self, n):
        """LOS variable (n, U, M) along each user's path, continuing ``zl``.

        ``los_process`` "gaussian": the AR(1) process with the coefficient exp(-V dt / los_corr_m) per step;
        "poisson_lines" (since 2.9.0): the variable is kept, or with the probability 1 - exp(-V dt / los_corr_m)
        redrawn as a new independent N(0, 1) value (the 1D analogue of the Poisson line process of the map), so
        that the LOS state itself has the correlation exp(-d / los_corr_m) over the distance d travelled.
        """
        if self.rng_j is None:
            g = self._ar1_users(self.rng_l, self.r_l, self.zl, n)
        else:
            new = self.rng_j.random((n, self.U, self.M)) >= self.r_l[None, :, None]
            w = self.rng_j.standard_normal((n, self.U, self.M))
            last = np.where(new, np.arange(n)[:, None, None], -1)     # step of the latest redraw, -1: none yet
            np.maximum.accumulate(last, axis=0, out=last)
            g = np.where(last >= 0, np.take_along_axis(w, np.maximum(last, 0), axis=0), self.zl[None])
        self.zl = g[-1].copy()
        return g

    def _he(self, d2, n):
        """Effective environment heights (n * U, M) of the UMa links, or None (h_E = 1 m)."""
        if self.he_u is None:
            return None
        u1, u2 = (np.tile(u, (n, 1)) for u in self.he_u)
        return uma_effective_height(u1, u2, np.maximum(d2, self.R.pl_min_distance_m), self.R.ue_height_m)

    def _soft_open(self, x, y, sites, n, shape):
        """Static part of the received power with the soft LOS state (open area, indoor; since 1.7.0).

        The LOS process along each user's path gives ``G + F(d)``; the LOS and NLOS powers, each with
        its own path loss and shadowing standard deviation on the same unit shadowing, are mixed with
        the weights LOS_soft^2 and 1 - LOS_soft^2 (TR 38.901 Eq. 7.6-18 and 7.6-19).
        """
        R, rmap = self.R, self.rmap
        d2 = rmap.layout.distances(x, y, sites)
        g = self._los_users(n)
        z = ndtri(np.clip(p_los(d2, R.pathloss, **self.los_kw), 1e-9, 1.0 - 1e-9)) - g.reshape(d2.shape)
        u = rmap.lookup_field(x, y).astype(np.float64) if rmap.has_field else np.zeros_like(d2)
        if self.own:
            o = self._ar1_users(self.rng_o, self.r_o, self.zo, n)
            self.zo = o[-1].copy()
            u += np.sqrt(1.0 - R.place_share) * o.reshape(d2.shape)
        args = (R.pathloss, R.carrier_ghz, R.bs_height_m, R.ue_height_m)
        he = self._he(d2, n)
        g_l = -path_loss(d2, True, *args, **radio_kwargs(R), h_e=he) + los_shadow_sd(d2, R) * u
        g_n = -path_loss(d2, False, *args, **radio_kwargs(R), h_e=he) + R.shadow_nlos_db * u
        w = soft_los_power_weight(z, R.carrier_ghz, R.soft_los_d_m)
        if self.keep_los or self.blockage is not None:
            self._los_w = w.reshape(shape)
        return mix_db(w, g_l, g_n).reshape(shape)

    def chunks(self) -> Iterator[Chunk]:
        """Yield :class:`Chunk` objects covering the whole run in order."""
        for k0, n, rs in self._large_scale():
            nm = -(-n // self.mp)
            rs += self.p0
            fad = None
            if self.fading is not None:
                g = np.empty((n, self.U, self.M, self.fading.n_f))
                for i in range(n):
                    g[i] = self.fading.gains()
                band = g[..., :self.n_rlm].mean(axis=-1)                   # mean gain over the PDCCH band
                rs += 10.0 * np.log10(np.maximum(band, 1e-30))
                fad = g / np.maximum(band, 1e-30)[..., None]
            l1 = rs[::self.mp] + self.R.l1_error_db * self.rng_m.standard_normal((nm, self.U, self.M))
            yield Chunk(k0, n, rs, np.exp(rs * LN10_10), l1, self.mp, fad, getattr(self, "n_rlm", 0))

    def raw_chunks(self) -> Iterator[tuple]:
        """``(k0, n, gain)`` per chunk: the site gain [dB] of every step, user and site without the transmit
        power and the antenna gains, with the per-user penetration loss (used by the beam and multi-carrier
        model of :mod:`handoverlab.channel.extended`; no L1 error is drawn)."""
        for k0, n, rs in self._large_scale():
            rs += self.pen
            yield k0, n, rs

    def _large_scale(self) -> Iterator[tuple]:
        """Path loss, LOS state, shadowing and time variation of every step, user and site [dB]."""
        R, rmap = self.R, self.rmap
        sites = rmap.layout.sites
        for k0 in range(0, self.S, self.chunk):
            k1 = min(self.S, k0 + self.chunk)
            n = k1 - k0
            x = self.X[k0:k1].ravel()
            y = self.Y[k0:k1].ravel()
            shape = (n, self.U, self.M)
            sig = None
            self._los_w = None
            if not rmap.is_grid and R.soft_los and R.los_model != "los":
                rs = self._soft_open(x, y, sites, n, shape)
            elif rmap.is_grid:
                rs = rmap.lookup(x, y).astype(np.float64).reshape(shape)
                if self.own:
                    s_los = R.shadow_los_db if R.shadow_los_far_db is None else los_shadow_sd(
                        rmap.layout.distances(x, y, sites), R)
                    sig = np.where(rmap.los_at(x, y), s_los, R.shadow_nlos_db).reshape(shape)
            else:
                d2 = rmap.layout.distances(x, y, sites)
                if R.los_model == "los":                  # every link LOS (TR 37.885 Table 6.2.1-2; since 1.11.0)
                    los = np.ones(d2.shape, dtype=bool)
                else:
                    g = self._los_users(n)
                    los = g.reshape(d2.shape) < ndtri(np.clip(p_los(d2, R.pathloss, **self.los_kw), 1e-9,
                                                              1.0 - 1e-9))
                rs = -path_loss(d2, los, R.pathloss, R.carrier_ghz, R.bs_height_m, R.ue_height_m,
                                **radio_kwargs(R), h_e=self._he(d2, n)).reshape(shape)
                sig = np.where(los, los_shadow_sd(d2, R), R.shadow_nlos_db).reshape(shape)
                if self.keep_los or self.blockage is not None:
                    self._los_w = los.reshape(shape)
                if rmap.has_field:
                    rs += rmap.lookup_field(x, y).astype(np.float64).reshape(shape) * sig
            if self.own and sig is not None:
                o = self._ar1_users(self.rng_o, self.r_o, self.zo, n)
                self.zo = o[-1].copy()
                rs += np.sqrt(1.0 - R.place_share) * sig * o
            if self.keep_los or self.blockage is not None:      # LOS power weight of every link (since 2.10.0)
                if self._los_w is None:                   # street grid: the LOS state of the map
                    self._los_w = rmap.los_at(x, y).reshape(shape)
                self.chunk_los = np.asarray(self._los_w, dtype=np.float32)
            nm = -(-n // self.mp)
            if self.blockage is not None and self.per_ray:
                self.chunk_blk = self.blockage.state(nm, self.mp)
            elif self.blockage is not None:               # once per L1 period, held (blockers move centimetres)
                sl = slice(0, n, self.mp)
                bl = self.blockage.factor_db(self.X[k0:k1][sl], self.Y[k0:k1][sl], self.H[k0:k1][sl], sites,
                                             self.chunk_los[sl].astype(float), nm, self.mp,
                                             rmap.layout)
                rs += np.repeat(bl, self.mp, axis=0)[:n]
            if R.time_var_db > 0:
                zt = _ar1(self.rng_t.standard_normal((nm, self.U, self.M)), self.r_t, self.zt)
                self.zt = zt[-1].copy()
                rs += R.time_var_db * np.repeat(zt, self.mp, axis=0)[:n]
            if self.ue_alpha is not None:                 # handheld UE element pattern (radio.ue_pattern)
                rs += np.repeat(self._ue_pattern_db(k0, k1), self.mp, axis=0)[:n]
            yield k0, n, rs

    def _ue_pattern_db(self, k0, k1) -> np.ndarray:
        """UE gain (nm, U, M) [dB] of every user towards every site at the L1 instants of steps k0 .. k1 - 1 (held
        over the L1 period, like the beam gains): the handheld UT of TR 38.901 clause 7.3 towards the geometric
        direction of the site (azimuth from the positions, zenith from the antenna heights)."""
        from .antenna import handheld_ue_gain_db
        x, y = self.X[k0:k1:self.mp], self.Y[k0:k1:self.mp]                 # (nm, U)
        dx, dy = self.rmap.layout.offsets(x, y)                             # site -> user (nearest image)
        dz = np.full(dx.shape, self.R.bs_height_m - self.R.ue_height_m)     # user -> site
        return handheld_ue_gain_db(-dx, -dy, dz, self.ue_alpha[None, :, None])
