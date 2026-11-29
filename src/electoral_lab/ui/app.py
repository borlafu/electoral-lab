"""Interfaz Streamlit para explorar ejecuciones.

Lanzar con:  uv run electoral ui

Modo solo lectura (app publicada): ELECTORAL_LAB_READONLY=1 como variable de entorno o como secreto de
Streamlit. En ese modo solo se muestra la instantánea de data/published/latest (generada con
`electoral publish`) y se oculta el panel de ejecución.

Veda de sondeos (art. 69.7 LOREG): en modo solo lectura la app no muestra resultados entre las fechas de
ELECTORAL_LAB_BLACKOUT (por defecto 2026-11-24/2026-11-29, hora de Madrid). Usa "off" para desactivarla.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import altair as alt
import numpy as np
import pandas as pd
import streamlit as st

from electoral_lab.geography.catalog import norm, provinces
from electoral_lab.storage import paths

st.set_page_config(page_title="Electoral Lab · 29-N", layout="wide")


# ---------------------------------------------------------------- carga
_TRUE = {"1", "true", "yes", "si", "sí", "on"}


DEFAULT_BLACKOUT = "2026-11-24/2026-11-29"


def setting(name: str) -> str | None:
    """Variable de entorno o, si no existe, secreto de Streamlit."""
    val = os.environ.get(name)
    if val is None:
        try:
            val = st.secrets.get(name)
        except Exception:  # sin secrets.toml: Streamlit lanza una excepción propia
            val = None
    return None if val is None else str(val).strip()


def is_readonly() -> bool:
    val = setting("ELECTORAL_LAB_READONLY")
    return val is not None and val.lower() in _TRUE


def blackout_window() -> tuple[date, date] | None:
    raw = setting("ELECTORAL_LAB_BLACKOUT") or DEFAULT_BLACKOUT
    if raw.lower() in {"off", "0", "false", "no", ""}:
        return None
    start, _, end = raw.partition("/")
    return date.fromisoformat(start), date.fromisoformat(end or start)


def today_madrid() -> date:
    fixed = setting("ELECTORAL_LAB_TODAY")  # solo para pruebas
    return date.fromisoformat(fixed) if fixed else datetime.now(ZoneInfo("Europe/Madrid")).date()


def published_run() -> Path | None:
    p = paths.PUBLISHED
    return p if (p / "manifest.json").exists() else None


def list_runs(readonly: bool = False) -> list[Path]:
    pub = published_run()
    if readonly:
        return [pub] if pub else []
    local = []
    if paths.RUNS.exists():
        local = sorted((p for p in paths.RUNS.iterdir() if (p / "manifest.json").exists()), reverse=True)
    return local + ([pub] if pub else [])


def run_label(p: Path) -> str:
    if p == paths.PUBLISHED:
        meta = p / "PUBLISHED.json"
        run_id = json.loads(meta.read_text()).get("run_id", p.name) if meta.exists() else p.name
        return f"Publicada · {run_id}"
    return p.name


@st.cache_data(show_spinner=False)
def load_run(run_dir: str) -> dict:
    d = Path(run_dir)
    out: dict = {"manifest": json.loads((d / "manifest.json").read_text())}
    for name in ["national_summary", "national_trend", "house_effects", "seats_national", "seats_province",
                 "votes_province", "pivotal", "polls_used"]:
        f = d / f"{name}.csv"
        out[name] = pd.read_csv(f, dtype={"province": str}) if f.exists() else pd.DataFrame()
    f = d / "pivotal_detail.json"
    out["pivotal_detail"] = json.loads(f.read_text()) if f.exists() else {}
    f = d / "PUBLISHED.json"
    out["published"] = json.loads(f.read_text()) if f.exists() else None
    f = d / "sims.npz"
    if f.exists():
        z = np.load(f, allow_pickle=True)  # fichero generado por el propio pipeline
        out["sims"] = {k: z[k] for k in z.files}
    return out


@st.cache_data(show_spinner=False)
def _packed_dist(run_dir: str) -> dict[str, np.ndarray]:
    f = Path(run_dir) / "dist_next.npz"
    if not f.exists():
        return {}
    with np.load(f) as z:
        return {k: z[k] for k in z.files}


def load_dist(run_dir: str, code: str, party: str) -> np.ndarray | None:
    f = Path(run_dir) / f"dist_next_{code}_{party}.npy"
    if f.exists():
        return np.load(f)
    return _packed_dist(run_dir).get(f"{code}_{party}")


# ---------------------------------------------------------------- barra lateral
st.sidebar.title("Electoral Lab")
st.sidebar.caption("Generales 29-N-2026 · eficacia marginal del voto")
READONLY = is_readonly()
runs = list_runs(READONLY)

if READONLY and (win := blackout_window()) and win[0] <= today_madrid() <= win[1]:
    st.title("Electoral Lab · 29-N")
    st.warning(
        f"Del {win[0]:%d/%m} al {win[1]:%d/%m} la app no muestra resultados. El artículo 69.7 de la LOREG prohíbe "
        "publicar, difundir o reproducir sondeos electorales durante los cinco días anteriores a la votación. "
        "El análisis volverá a estar disponible después de las elecciones."
    )
    st.markdown("El código y la metodología siguen disponibles en "
                "[github.com/borlafu/electoral-lab](https://github.com/borlafu/electoral-lab).")
    st.stop()

if READONLY:
    st.sidebar.info(
        "Análisis precalculado para las 52 circunscripciones. Para otros escenarios, ejecuta la app en local: "
        "[github.com/borlafu/electoral-lab](https://github.com/borlafu/electoral-lab)."
    )


def fmt_secs(x: float) -> str:
    m, s = divmod(int(x), 60)
    return f"{m} min {s:02d} s" if m else f"{s} s"


def run_panel() -> None:
    """Panel para lanzar el pipeline desde la interfaz (solo en local)."""
    catalog = provinces()
    all_provs = st.checkbox("Todas las circunscripciones", value=False)
    provs = st.multiselect(
        "Circunscripciones para E_p,c",
        sorted(catalog, key=lambda c: norm(catalog[c].name)),
        format_func=lambda c: catalog[c].name,
        default=[],
        disabled=all_provs,
        placeholder="Selecciona una o varias circunscripciones",
        key="run_provinces",
    )
    if all_provs:
        st.caption(f"Se calculará E_p,c en las {len(catalog)} circunscripciones. Puede tardar más.")
    elif not provs:
        st.caption("Selecciona al menos una circunscripción o marca todas.")
    nsims = st.number_input("Simulaciones", 2000, 100000, 20000, step=2000)
    sigma = st.slider("Escala σ territorial", 0.4, 1.5, 1.0, 0.1)
    refresh = st.checkbox("Actualizar fuentes antes (requiere red)", value=False)
    if st.button("Ejecutar pipeline", disabled=not (all_provs or provs)):
        base = [sys.executable, "-u", "-m", "electoral_lab.cli.main"]
        selection = ["--all"] if all_provs else provs
        run_cmd = [*base, "run", *selection, "--sims", str(int(nsims)), "--progress",
                   "--set", f"territorial.sigma_scale={sigma}"]
        # Cada fase ocupa un tramo de la barra; la actualización de fuentes (opcional) va primero.
        stages = ([("Actualizando fuentes…", [*base, "sources", "refresh"])] if refresh else []) \
            + [("Ejecutando pipeline…", run_cmd)]
        bar = st.progress(0.0, text="Preparando…")
        status = st.empty()
        t0 = time.monotonic()
        log, failed = "", False
        for i, (label, cmd) in enumerate(stages):
            lo, hi = i / len(stages), (i + 1) / len(stages)
            bar.progress(lo, text=label)
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                    cwd=paths.ROOT, bufsize=1)
            for line in proc.stdout:
                if line.startswith("@@PROGRESS\t"):
                    _, frac, msg = line.rstrip("\n").split("\t", 2)
                    f = lo + (hi - lo) * float(frac)
                    elapsed = time.monotonic() - t0
                    eta = f" · restante aprox. {fmt_secs(elapsed * (1 - f) / f)}" if f > 0.05 else ""
                    bar.progress(min(f, 1.0), text=f"{msg}  ({f:.0%})")
                    status.caption(f"Transcurrido: {fmt_secs(elapsed)}{eta}")
                else:
                    log += line
            failed = proc.wait() != 0
            if failed:
                break
        elapsed = time.monotonic() - t0
        if failed:
            bar.progress(1.0, text="La ejecución ha fallado")
        else:
            bar.progress(1.0, text=f"Completado en {fmt_secs(elapsed)}")
        status.empty()
        st.code(log[-4000:])
        if failed:
            st.error("La ejecución ha fallado. Revisa el registro anterior.")
        st.cache_data.clear()


if not READONLY:
    with st.sidebar.expander("Nueva ejecución", expanded=not runs):
        run_panel()
    runs = list_runs(READONLY)

if not runs:
    if READONLY:
        st.warning("Todavía no hay un análisis publicado. Genera uno con `electoral run --all` y "
                   "`electoral publish`.")
    else:
        st.info('No hay ejecuciones todavía. Lanza `uv run electoral run "A Coruña" Madrid`, '
                "`uv run electoral run --all` o usa el panel lateral.")
    st.stop()

if len(runs) > 1:
    run_dir = st.sidebar.selectbox("Ejecución", runs, format_func=run_label)
else:
    run_dir = runs[0]
    st.sidebar.markdown(f"**Ejecución:** {run_label(run_dir)}")
R = load_run(str(run_dir))
M = R["manifest"]
if R.get("published"):
    st.sidebar.markdown(f"**Publicado:** {R['published'].get('published_at', '')[:16].replace('T', ' ')} UTC")
st.sidebar.markdown(
    f"**Último sondeo:** {M.get('last_poll')}  \n**Sondeos usados:** {M.get('n_polls')}  \n"
    f"**Simulaciones:** {M.get('n_sims'):,}  \n**Semilla:** {M.get('seed')}  \n"
    f"**Hash datos/config:** `{M.get('data_hash')}` / `{M.get('config_hash')}`"
)

tab_e, tab_n, tab_c, tab_f, tab_a = st.tabs(
    ["Efecto marginal E_p,c", "Modelo nacional", "Circunscripción", "Fuentes y sondeos", "Auditoría"]
)

# ---------------------------------------------------------------- E_p,c
with tab_e:
    st.header("Eficacia marginal de un voto")
    st.markdown(
        r"$E_{p,c}=\Pr(\text{un voto adicional a } p \text{ en } c \text{ cambia el reparto de escaños})$. "
        "Se muestra por 100 000 votos y como «1 entre N»."
    )
    piv = R["pivotal"]
    if piv.empty:
        st.warning("Esta ejecución no calculó E_p,c.")
    else:
        names = piv.drop_duplicates("province")[["province", "province_name"]].values.tolist()
        code = st.selectbox("Circunscripción", [c for c, _ in names],
                            format_func=lambda c: dict(names)[c], key="pivotal_province")
        sub = piv[piv.province == code].sort_values("E", ascending=False)
        show = sub[["party", "seats_mean", "E_per_100k", "one_in", "M1000", "direct_M1000",
                    "median_votes_to_next", "top_displaced"]].rename(columns={
                        "party": "Partido", "seats_mean": "Escaños (media)", "E_per_100k": "E ×100k",
                        "one_in": "1 entre", "M1000": "P(+1000 votos cambian)", "direct_M1000": "Contraste MC",
                        "median_votes_to_next": "Votos al siguiente (mediana)", "top_displaced": "Desplaza a"})
        st.dataframe(show.style.format({"Escaños (media)": "{:.2f}", "E ×100k": "{:.3f}", "1 entre": "{:,.0f}",
                                        "P(+1000 votos cambian)": "{:.4f}", "Contraste MC": "{:.4f}",
                                        "Votos al siguiente (mediana)": "{:,.0f}"}),
                     width="stretch", hide_index=True)
        chart = alt.Chart(sub).mark_bar().encode(
            x=alt.X("E_per_100k:Q", title="E por 100 000 votos"),
            y=alt.Y("party:N", sort="-x", title=None),
            tooltip=["party", alt.Tooltip("E_per_100k:Q", format=".3f"), alt.Tooltip("one_in:Q", format=",.0f")],
        )
        st.altair_chart(chart, width="stretch")

        party = st.selectbox("Detalle de partido", sub.party.tolist())
        det = R["pivotal_detail"].get(f"{code}_{party}", {})
        c1, c2 = st.columns(2)
        with c1:
            st.subheader("A quién quitaría el escaño")
            if det.get("displaced"):
                dd = pd.DataFrame({"partido": list(det["displaced"]), "prob": list(det["displaced"].values())})
                st.altair_chart(alt.Chart(dd).mark_bar().encode(
                    x=alt.X("prob:Q", axis=alt.Axis(format="%")), y=alt.Y("partido:N", sort="-x")),
                    width="stretch")
            if det.get("causes"):
                st.caption("Causa del cambio: " + ", ".join(f"{k} {v:.0%}" for k, v in det["causes"].items()))
        with c2:
            st.subheader("Votos que faltan para el siguiente escaño")
            dist = load_dist(str(run_dir), code, party)
            if dist is not None:
                v = pd.DataFrame({"votos": dist[np.isfinite(dist)]})
                v = v[v.votos < v.votos.quantile(0.98)]
                st.altair_chart(alt.Chart(v).mark_bar().encode(
                    x=alt.X("votos:Q", bin=alt.Bin(maxbins=60), title="votos adicionales"),
                    y=alt.Y("count():Q", title="simulaciones")), width="stretch")
        st.caption("Estimador Rao-Blackwell condicional (densidad del umbral en 0). "
                   "«Contraste MC» = Monte Carlo directo con +1000 votos, como validación.")

# ---------------------------------------------------------------- nacional
with tab_n:
    st.header("Intención de voto nacional (día de la elección)")
    ns = R["national_summary"]
    if not ns.empty:
        t = ns[["group", "E_mean", "E_lo", "E_hi", "n_obs", "house_sd"]].copy()
        for c in ["E_mean", "E_lo", "E_hi"]:
            t[c] = 100 * t[c]
        st.dataframe(t.rename(columns={"group": "Grupo", "E_mean": "% medio", "E_lo": "% p05", "E_hi": "% p95",
                                       "n_obs": "Sondeos", "house_sd": "σ efecto casa"}),
                     width="stretch", hide_index=True)
    tr = R["national_trend"]
    if not tr.empty:
        groups = st.multiselect("Grupos", sorted(tr.group.unique()), default=["PP", "PSOE", "VOX", "FA_FV"])
        tt = tr[tr.group.isin(groups)].copy()
        tt["date"] = pd.to_datetime(tt["date"])
        base = alt.Chart(tt).encode(x="date:T", color="group:N")
        st.altair_chart(base.mark_area(opacity=0.2).encode(y=alt.Y("lo:Q", axis=alt.Axis(format="%"), title="cuota"),
                                                            y2="hi:Q") + base.mark_line().encode(y="share:Q"),
                        width="stretch")
    st.subheader("Escaños nacionales")
    sn = R["seats_national"]
    if not sn.empty:
        st.dataframe(sn.rename(columns={"party": "Partido", "mean": "Media", "p05": "p05", "p50": "Mediana",
                                        "p95": "p95", "p_largest": "P(1º)"}),
                     width="stretch", hide_index=True)
    b = M.get("bloc_summary", {})
    if b:
        st.metric("P(PP+VOX ≥ 176)", f"{b.get('p_right_majority', 0):.0%}")
    sims = R.get("sims")
    if sims is not None:
        ents = [str(e) for e in sims["entities"]]
        p = st.selectbox("Distribución de escaños", ents, index=0)
        h = pd.DataFrame({"escaños": sims["seats_total"][:, ents.index(p)]})
        st.altair_chart(alt.Chart(h).mark_bar().encode(x=alt.X("escaños:O"), y="count():Q"),
                        width="stretch")

# ---------------------------------------------------------------- circunscripción
with tab_c:
    st.header("Resultados simulados por circunscripción")
    sp, vp = R["seats_province"], R["votes_province"]
    if not sp.empty:
        names = sp.drop_duplicates("province").set_index("province")["province_name"].to_dict()
        code = st.selectbox("Provincia", list(names), format_func=lambda c: f"{names[c]} ({c})")
        s = sp[sp.province == code].merge(vp[vp.province == code], on=["province", "party"], how="left")
        s = s[(s["mean"] > 0.01) | (s.share_mean > 0.01)].sort_values("mean", ascending=False)
        st.caption(f"{int(s.seats_total.iloc[0])} escaños en juego")
        for c in ["share_mean", "share_p05", "share_p95"]:
            s[c] = 100 * s[c]
        st.dataframe(s[["party", "share_mean", "share_p05", "share_p95", "p_over_3pct", "mean", "p05", "p95",
                        "p_at_least_1"]].rename(columns={
                            "party": "Partido", "share_mean": "% voto", "share_p05": "% p05", "share_p95": "% p95",
                            "p_over_3pct": "P(≥3%)", "mean": "Escaños", "p05": "Esc. p05", "p95": "Esc. p95",
                            "p_at_least_1": "P(≥1 escaño)"}),
                     width="stretch", hide_index=True)

# ---------------------------------------------------------------- fuentes
with tab_f:
    st.header("Sondeos usados y efectos casa")
    pu = R["polls_used"]
    st.dataframe(pu.sort_values("fieldwork_end", ascending=False), width="stretch", hide_index=True)
    he = R["house_effects"]
    if not he.empty:
        g = st.selectbox("Efecto casa del grupo", sorted(he.group.unique()))
        st.altair_chart(alt.Chart(he[he.group == g]).mark_bar().encode(
            x=alt.X("house_logit:Q", title="sesgo (logit)"), y=alt.Y("pollster:N", sort="-x")),
            width="stretch")
    st.subheader("Ficheros de datos")
    st.json(M.get("data_files", {}))

# ---------------------------------------------------------------- auditoría
with tab_a:
    st.header("Auditoría y reproducibilidad")
    st.markdown(f"**Modelo σ territorial:** {M.get('sigma_model', {}).get('notes', '')}")
    st.markdown(f"**Error de calibración nacional:** {M.get('calib_error', float('nan')):.4f}")
    st.json(M, expanded=False)
    try:
        st.code(f"uv run electoral report {run_dir.relative_to(paths.ROOT)}")
    except ValueError:
        st.code(f"uv run electoral report {run_dir}")
