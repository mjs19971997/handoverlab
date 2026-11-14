# SPDX-License-Identifier: MIT
"""Base-station antenna of TR 38.901 clause 7.3 and the SSB beams of the beam model (since 1.10.0).

* Element pattern of Table 7.3-1: A(theta, phi) = -min(-(A_V + A_H), A_m) with
  A_V = -min(12 ((theta - 90) / 65)^2, SLA_V), A_H = -min(12 (phi / 65)^2, A_m),
  SLA_V = A_m = 30 dB, plus the maximum directional gain G_E,max = 8 dBi (theta
  zenith angle, phi azimuth from the boresight, degrees).  A larger A_m (since
  2.3.0, ``radio.beams.am_db``) lowers the back lobe of the element.
* Panel: a uniform rectangular array of M rows and N columns of
  single-polarised elements at d_V = d_H = lambda / 2 (Figure 7.3-1).
* Beams: separable DFT weights.  The vertical weights are those of Eq. 7.3-1,
  w_m = exp(-j pi (m - 1) cos(theta_etilt)) / sqrt(M); the horizontal weights
  steer the same way to the azimuth phi_b of SSB beam b,
  w_n = exp(-j pi (n - 1) sin(theta_etilt) sin(phi_b)) / sqrt(N).  The array
  gain in the direction (theta, phi) is then
  |sum_m e^{j pi m (cos theta - cos theta_t)}|^2 / M x
  |sum_n e^{j pi n (sin theta sin phi - sin theta_t sin phi_b)}|^2 / N
  (M N in the steered direction).  The beam codebook (azimuths spread evenly
  over the sector) is a deployment choice; TR 38.901 does not fix it.
* UE receive beams (since 2.4.0, optional): 1, 2 or 4 panels per UE with the
  element of TR 38.802 Table A.2.1-8 (model 1) and DFT receive beams formed
  the same way (:func:`ue_beam_gains_db`).  Polarisation is not modelled: a
  panel is an array of M x N elements of one polarisation.
* Handheld UT (optional, ``radio.ue_pattern``): two elements of TR 38.901
  Table 7.3-2 at the short-edge centres of the device of clause 7.3, the
  device rotated by Eq. (7.1-2) (:func:`handheld_ue_gain_db`).
"""
from __future__ import annotations

import math

import numpy as np

G_E_MAX_DB = 8.0          # TR 38.901 Table 7.3-1


def element_gain_db(theta_deg, phi_deg, am_db: float = 30.0):
    """Gain of one element: 8 dBi + A(theta, phi) of Table 7.3-1 (3 dB beam widths 65 deg, SLA_V 30 dB, front-to-back
    ratio A_m ``am_db``, 30 dB in the table)."""
    av = -np.minimum(12.0 * ((theta_deg - 90.0) / 65.0) ** 2, 30.0)
    ah = -np.minimum(12.0 * (phi_deg / 65.0) ** 2, am_db)
    return 8.0 - np.minimum(-(av + ah), am_db)


def ula_gain(psi, n: int):
    """|sum_{k<n} exp(j k psi)|^2 / n for phase steps ``psi`` [rad] (array factor, peak n)."""
    psi = np.asarray(psi)
    if psi.dtype != np.float32:
        psi = psi.astype(float)
    s = np.sin(0.5 * psi)
    small = np.abs(s) < 1e-12
    r = np.sin(0.5 * n * psi) / np.where(small, 1.0, s)
    return np.where(small, float(n), r * r / n)


def beam_azimuths_deg(n_ssb: int, span_deg: float) -> np.ndarray:
    """Azimuths of the SSB beams relative to the sector boresight, spread evenly over ``span_deg``."""
    return -0.5 * span_deg + (np.arange(n_ssb) + 0.5) * span_deg / n_ssb


def beam_gain_db(theta_deg, phi_deg, beam_phi_deg, tilt_deg: float, m: int, n: int, am_db: float = 30.0,
                 element=None):
    """Gain [dBi] of the SSB beams towards (theta, phi).

    ``theta_deg`` and ``phi_deg`` (any shape S) are the zenith angle and the azimuth
    from the sector boresight; ``beam_phi_deg`` (B,) the beam azimuths.  Returns
    shape S + (B,): element gain + vertical + horizontal array gain.  ``am_db`` is A_m of the element (Table 7.3-1:
    30 dB); ``element`` (since 2.4.0) replaces the element pattern by a function of (theta, phi) [dBi].
    """
    dt = np.float32 if np.asarray(theta_deg).dtype == np.float32 else float
    th = np.radians(np.asarray(theta_deg, dtype=dt))
    ph = np.radians(np.asarray(phi_deg, dtype=dt))
    tt = math.radians(tilt_deg)
    pb = np.radians(np.asarray(beam_phi_deg, dtype=dt))
    if element is None:
        ge = element_gain_db(np.asarray(theta_deg, dtype=dt), np.asarray(phi_deg, dtype=dt), am_db)
    else:
        ge = element(np.asarray(theta_deg, dtype=dt), np.asarray(phi_deg, dtype=dt))
    gv = ula_gain(dt(math.pi) * (np.cos(th) - dt(math.cos(tt))), m)
    gh = ula_gain(dt(math.pi) * (np.sin(th) * np.sin(ph))[..., None] - dt(math.pi * math.sin(tt)) * np.sin(pb), n)
    return (ge + 10.0 * np.log10(np.maximum(gv, 1e-30)))[..., None] + 10.0 * np.log10(np.maximum(gh, 1e-30))


def wrap_deg(a):
    """Angle wrapped to [-180, 180) degrees."""
    return (np.asarray(a) + 180.0) % 360.0 - 180.0


# ---------------------------------------------------------------- UE receive beams (since 2.4.0)
#: element of UE antenna radiation pattern model 1, TR 38.802 V14.2.0 Table A.2.1-8: 3 dB beam widths, SLA_V,
#: A_m [deg, dB] and G_E,max [dBi]
UE_THETA_3DB = 90.0
UE_PHI_3DB = 90.0
UE_SLA_V_DB = 25.0
UE_AM_DB = 25.0
UE_G_E_MAX_DB = 5.0


def ue_element_gain_db(theta_deg, phi_deg):
    """Gain of one UE element [dBi] in the panel's coordinate system: G_E,max + A(theta, phi) of TR 38.802
    Table A.2.1-8 (model 1), A = -min(-(A_V + A_H), A_m), A_V = -min(12 ((theta - 90) / theta_3dB)^2, SLA_V),
    A_H = -min(12 (phi / phi_3dB)^2, A_m)."""
    av = -np.minimum(12.0 * ((theta_deg - 90.0) / UE_THETA_3DB) ** 2, UE_SLA_V_DB)
    ah = -np.minimum(12.0 * (phi_deg / UE_PHI_3DB) ** 2, UE_AM_DB)
    return UE_G_E_MAX_DB - np.minimum(-(av + ah), UE_AM_DB)


def ue_beam_gains_db(theta_deg, az_deg, bearing_deg, panels: int, step_deg: float, m: int, n: int,
                     beam_az_deg, tilt_deg: float) -> np.ndarray:
    """Gains [dBi] of the receive beams of a UE towards arrival directions (zenith ``theta_deg``, azimuth
    ``az_deg`` in the global system; any shape S).

    The first panel faces the bearing ``bearing_deg`` (shape S, or broadcastable), panel p faces
    ``bearing_deg + p * step_deg``; every panel is broadside to the horizon (Theta = 90 deg, TR 38.802
    Table A.2.1-4), so the zenith angle in its system is the global one.  The receive beams of a panel are
    DFT beams (as in :func:`beam_gain_db`) steered to ``tilt_deg`` and the azimuths ``beam_az_deg`` (Q,)
    from the panel's broadside.  Returns shape S + (panels, Q): element gain + vertical + horizontal array
    gain, peak G_E,max + 10 log10(M N).
    """
    th = np.asarray(theta_deg, dtype=float)
    out = []
    for p in range(panels):
        phi = wrap_deg(np.asarray(az_deg, dtype=float) - np.asarray(bearing_deg, dtype=float) - p * step_deg)
        out.append(beam_gain_db(th, phi, beam_az_deg, tilt_deg, m, n, element=ue_element_gain_db))
    return np.stack(out, axis=-2)


# ---------------------------------------------------------------- handheld UT element (radio.ue_pattern)
#: element of the handheld UT, TR 38.901 V19.5.0 Table 7.3-2: 3 dB beam widths [deg], SLA_V and A_max [dB],
#: G_E,max [dBi]
HH_THETA_3DB = 125.0
HH_PHI_3DB = 125.0
HH_SLA_V_DB = 22.5
HH_A_MAX_DB = 22.5
HH_G_E_MAX_DB = 5.3
#: UT rotation of TR 38.901 clause 7.3 "for all other cases": Omega_UT,beta = 45 deg, Omega_UT,gamma = 0 deg
#: (Omega_UT,alpha uniform in 0 - 360 deg, drawn per user)
HH_BETA_DEG = 45.0
HH_GAMMA_DEG = 0.0
#: the two receive elements at the centres of the short edges of the 15 cm x 7 cm device (candidate locations 4
#: and 8 of Figure 7.3-2, at x' = +7.5 cm and -7.5 cm): bearing, tilt, roll [deg] of their double-primed systems in
#: the UT LCS, TR 38.901 Table A.6-1 (each oriented along the vector from the device centre to its location)
HH_ELEMENTS = ((0.0, 0.0, 90.0), (180.0, 0.0, 90.0))


def _to_lcs(x, y, z, alpha_deg, beta_deg, gamma_deg):
    """Coordinates in an LCS rotated by (alpha, beta, gamma) from its parent system: R^-1 (x, y, z) with
    R = R_Z(alpha) R_Y(beta) R_X(gamma) of TR 38.901 Eq. (7.1-2) (R^-1 = R^T, Eq. 7.1-3)."""
    a, b, g = (np.radians(np.asarray(v, dtype=float)) for v in (alpha_deg, beta_deg, gamma_deg))
    ca, sa, cb, sb, cg, sg = np.cos(a), np.sin(a), np.cos(b), np.sin(b), np.cos(g), np.sin(g)
    x1, y1 = ca * x + sa * y, -sa * x + ca * y                          # R_Z(alpha)^T
    x2, z2 = cb * x1 - sb * z, sb * x1 + cb * z                         # R_Y(beta)^T
    return x2, cg * y1 + sg * z2, -sg * y1 + cg * z2                    # R_X(gamma)^T


def handheld_element_gain_db(theta_deg, phi_deg):
    """Gain of one handheld UT element [dBi] in its own system (pointing at theta'' = 90 deg, phi'' = 0 deg):
    G_E,max + A''(theta'', phi'') of TR 38.901 Table 7.3-2, A'' = -min(-(A_V + A_H), A_max),
    A_V = -min(12 ((theta'' - 90) / 125)^2, 22.5), A_H = -min(12 (phi'' / 125)^2, 22.5)."""
    av = -np.minimum(12.0 * ((theta_deg - 90.0) / HH_THETA_3DB) ** 2, HH_SLA_V_DB)
    ah = -np.minimum(12.0 * (phi_deg / HH_PHI_3DB) ** 2, HH_A_MAX_DB)
    return HH_G_E_MAX_DB - np.minimum(-(av + ah), HH_A_MAX_DB)


def handheld_gains_db(dx, dy, dz, alpha_deg, beta_deg: float = HH_BETA_DEG, gamma_deg: float = HH_GAMMA_DEG):
    """Gains [dBi] (S + (2,)) of the two elements of a handheld UT towards the directions (dx, dy, dz) (any shape
    S, global system, from the UE), the device rotated by (alpha, beta, gamma) (alpha broadcastable to S)."""
    r = np.sqrt(dx * dx + dy * dy + dz * dz)
    r = np.where(r > 0.0, r, 1.0)
    x, y, z = _to_lcs(dx / r, dy / r, dz / r, alpha_deg, beta_deg, gamma_deg)          # UT LCS
    out = []
    for a_u, b_u, g_u in HH_ELEMENTS:
        xe, ye, ze = _to_lcs(x, y, z, a_u, b_u, g_u)                                    # element system
        th = np.degrees(np.arccos(np.clip(ze, -1.0, 1.0)))
        ph = np.degrees(np.arctan2(ye, xe))
        out.append(handheld_element_gain_db(th, ph))
    return np.stack(out, axis=-1)


def handheld_ue_gain_db(dx, dy, dz, alpha_deg, beta_deg: float = HH_BETA_DEG, gamma_deg: float = HH_GAMMA_DEG):
    """UE gain [dB] of a handheld UT towards (dx, dy, dz): the mean of the two elements' linear gains (incoherent
    combining of the two receive branches, :func:`handheld_gains_db`)."""
    g = handheld_gains_db(dx, dy, dz, alpha_deg, beta_deg, gamma_deg)
    return 10.0 * np.log10(np.exp(g * (math.log(10.0) / 10.0)).mean(-1))
