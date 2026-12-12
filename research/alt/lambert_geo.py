"""Lambert sweep leo_equatorial -> geo_ring (or other node) from ops/live/catalog.json J2000 elements.
Usage: python3 research/alt/lambert_geo.py <target> <tick0> <tick1> [origin=leo_equatorial]
Solver copied from SZX scratch orb/lam.py (verified vs server true_anomaly at t801/t1080).
Read-only; t_hours = tick * 8.64."""
import json, math, sys, os
import numpy as np
HERE = os.path.dirname(os.path.abspath(__file__))
c = json.load(open(os.path.join(HERE, "..", "..", "ops", "live", "catalog.json")))
N = {n['id']: n for n in c['nodes']}
mu = 398600.4418
H = 8.64

def kep(el, t_h):
    a = el['a']; e = el['e']; T = el['period_hours']
    M = math.radians(el['mean_anomaly_0_deg']) + 2 * math.pi * (t_h / T)
    M = math.remainder(M, 2 * math.pi); E = M
    for _ in range(30):
        E -= (E - e * math.sin(E) - M) / (1 - e * math.cos(E))
    xp = a * (math.cos(E) - e); yp = a * math.sqrt(1 - e * e) * math.sin(E)
    n = 2 * math.pi / (T * 3600); Edot = n / (1 - e * math.cos(E))
    vxp = -a * math.sin(E) * Edot; vyp = a * math.sqrt(1 - e * e) * math.cos(E) * Edot
    i = math.radians(el['inc_deg']); O = math.radians(el['lon_asc_node_deg']); w = math.radians(el['arg_periapsis_deg'])
    cO, sO, cw, sw, ci, si = math.cos(O), math.sin(O), math.cos(w), math.sin(w), math.cos(i), math.sin(i)
    R = np.array([[cO*cw-sO*sw*ci, -cO*sw-sO*cw*ci], [sO*cw+cO*sw*ci, -sO*sw+cO*cw*ci], [sw*si, cw*si]])
    nu = 2 * math.atan2(math.sqrt(1 + e) * math.sin(E / 2), math.sqrt(1 - e) * math.cos(E / 2))
    return R @ np.array([xp, yp]), R @ np.array([vxp, vyp]), math.degrees(nu) % 360

def stumpC(z):
    if z > 1e-8: return (1 - math.cos(math.sqrt(z))) / z
    if z < -1e-8: return (math.cosh(math.sqrt(-z)) - 1) / (-z)
    return 0.5
def stumpS(z):
    if z > 1e-8: s = math.sqrt(z); return (s - math.sin(s)) / s**3
    if z < -1e-8: s = math.sqrt(-z); return (math.sinh(s) - s) / s**3
    return 1 / 6
def lambert(r1, r2, tof, longway):
    R1 = np.linalg.norm(r1); R2 = np.linalg.norm(r2)
    th = math.acos(np.clip(r1 @ r2 / (R1 * R2), -1, 1))
    if longway: th = 2 * math.pi - th
    A = math.sin(th) * math.sqrt(R1 * R2 / (1 - math.cos(th)))
    if abs(A) < 1e-9: return None
    def y(z): return R1 + R2 + A * (z * stumpS(z) - 1) / math.sqrt(stumpC(z))
    def F(z):
        yy = y(z)
        if yy < 0: return None
        return (yy / stumpC(z))**1.5 * stumpS(z) + A * math.sqrt(yy) - math.sqrt(mu) * tof
    zs = np.linspace(-16 * math.pi**2, 4 * math.pi**2 - 1e-6, 1500)
    prev = None; root = None
    for z in zs:
        f = F(z)
        if f is None: prev = None; continue
        if prev is not None and prev[1] * f < 0:
            a, b = prev[0], z; fa = prev[1]
            for _ in range(60):
                m = (a + b) / 2; fm = F(m)
                if fm is None: a = m; continue
                if fa * fm <= 0: b = m
                else: a = m; fa = fm
            root = (a + b) / 2; break
        prev = (z, f)
    if root is None: return None
    yy = y(root); f = 1 - yy / R1; g = A * math.sqrt(yy / mu); gd = 1 - yy / R2
    return (r2 - f * r1) / g, (gd * r2 - r1) / g

if __name__ == "__main__":
    tgt = sys.argv[1]; k0 = int(sys.argv[2]); k1 = int(sys.argv[3])
    org = sys.argv[4] if len(sys.argv) > 4 else "leo_equatorial"
    t_cat = c['tick'] * H
    for i in (org, tgt):
        _, _, nu = kep(N[i]['orbital_elements'], t_cat)
        print(i, 'nu_model', round(nu, 2), 'nu_server', round(N[i]['state_vector'].get('true_anomaly_deg', float('nan')), 2))
    LE = N[org]['orbital_elements']; TE = N[tgt]['orbital_elements']
    for k in range(k0, k1 + 1):
        td = k * H
        r1, vl, _ = kep(LE, td)
        best = None
        for tof in [x * 0.25 for x in range(4, 200)]:
            r2, vt, _ = kep(TE, td + tof)
            for lw in ((False,) if os.environ.get("SHORT") else (False, True)):
                s = lambert(r1, r2, tof * 3600, lw)
                if s is None: continue
                v1, v2 = s
                dv1 = np.linalg.norm(v1 - vl); dv2 = np.linalg.norm(vt - v2)
                if best is None or dv1 + dv2 < best[0]: best = (dv1 + dv2, dv1, dv2, tof, lw)
        print(tgt, 'depart_tick', k, 'best %.3f km/s (dv1 %.3f dv2 %.3f) tof_h %.2f longway %s' % best, flush=True)
