#!/usr/bin/env python3
"""Lee las métricas de los posts de @crisodevelop y las saca en CSV.

POR QUÉ VIVE AQUÍ Y NO EN LA MAC. El token de Instagram está en los secrets de
este repo y no baja al portátil, que es la regla de toda la cola. (La red de
casa ya dejó de bloquear graph.instagram.com, comprobado el 11 dic 2026, pero
eso no cambia dónde debe vivir el token.) Así que esto se corre como workflow,
escribe el CSV en el runner y lo sube como artefacto. NO escribe en el repo:
el workflow pide `contents: read` y se queda así.

PARA QUÉ. Hasta ahora cada formato se medía contra sí mismo: los carruseles de
héroe oculto tienen su tabla en el repo de Editor MAX y de los reels no había
nada. Sin estos datos la pregunta «¿video o carrusel?» no se puede contestar.

LO QUE NO HACE. No publica, no borra, no modifica nada. Solo GET.
"""
import csv
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone

import requests

API = "https://graph.instagram.com"
VERSION = "v23.0"

# Las métricas que se piden por post. No todas valen para todos los tipos y la
# API cambia cuáles acepta cada temporada, así que primero se piden todas de
# golpe y, si Meta rechaza el lote, se repiten de una en una. Ese reintento es
# lo que hace que el script no se caiga cada vez que Meta jubila una métrica.
METRICAS = [
    "reach",             # cuánta gente distinta lo vio
    "saved",             # LA QUE DECIDE en los posts de enseñar
    "shares",            # la que mueve el alcance en esta cuenta
    "comments",
    "likes",
    "total_interactions",
    "views",             # sustituyó a «plays» en los reels
    "profile_visits",
    "follows",
    # LAS DOS QUE DECIDEN EN UN TRIAL. Criso mide los reels por tiempo medio
    # y no por vistas: un reel con muchas vistas y dos segundos de media es
    # un reel que la gente saltó. Van las últimas a propósito, porque solo
    # valen para REELS: en un carrusel Meta las rechaza y el reintento de
    # una en una las deja en `metricas_caidas` sin tumbar el resto.
    "ig_reels_avg_watch_time",        # milisegundos de media por vista
    "ig_reels_video_view_total_time",  # milisegundos sumados de todas
]


def pedir(ruta, **params):
    params["access_token"] = os.environ["IG_TOKEN"]
    r = requests.get(f"{API}/{VERSION}/{ruta}", params=params, timeout=60)
    try:
        j = r.json()
    except ValueError:
        j = {"error": {"message": r.text[:200]}}
    if r.status_code != 200 or "error" in j:
        # El token NUNCA se imprime: el mensaje de Meta se devuelve pelado.
        return None, j.get("error", {}).get("message", f"HTTP {r.status_code}")
    return j, None


def metricas_de(mid):
    """Las métricas de un post. Lote primero, y si no, una por una."""
    j, err = pedir(f"{mid}/insights", metric=",".join(METRICAS))
    if j is not None:
        return {d["name"]: d["values"][0]["value"] for d in j.get("data", [])}, []

    salida, caidas = {}, []
    for m in METRICAS:
        j, err = pedir(f"{mid}/insights", metric=m)
        if j is None:
            caidas.append(m)
            continue
        for d in j.get("data", []):
            salida[d["name"]] = d["values"][0]["value"]
        time.sleep(0.15)          # sin prisa: el límite es por usuario
    return salida, caidas


def main():
    dias = int(os.environ.get("DIAS", "180"))
    tope = int(os.environ.get("TOPE", "300"))
    desde = datetime.now(timezone.utc) - timedelta(days=dias)

    campos = ("id,media_type,media_product_type,caption,timestamp,permalink,"
              "like_count,comments_count")
    posts, ruta, params = [], "me/media", {"fields": campos, "limit": 50}

    while ruta and len(posts) < tope:
        j, err = pedir(ruta, **params)
        if j is None:
            sys.exit(f"Instagram rechazó la lista de posts: {err}")
        lote = j.get("data", [])
        posts += lote
        # El feed viene del más nuevo al más viejo: en cuanto uno se sale de la
        # ventana, lo que queda detrás también, y se deja de pedir páginas.
        if lote and datetime.fromisoformat(lote[-1]["timestamp"]) < desde:
            break
        sig = j.get("paging", {}).get("cursors", {}).get("after")
        if not sig:
            break
        params = {"fields": campos, "limit": 50, "after": sig}

    posts = [p for p in posts if datetime.fromisoformat(p["timestamp"]) >= desde]
    print(f"{len(posts)} posts en los últimos {dias} días", file=sys.stderr)

    filas, sin_metricas = [], 0
    for n, p in enumerate(posts, 1):
        met, caidas = metricas_de(p["id"])
        if not met:
            sin_metricas += 1
        alcance = met.get("reach") or 0
        guardados = met.get("saved") or 0
        compartidos = met.get("shares") or 0
        filas.append({
            "fecha": p["timestamp"][:10],
            "hora": p["timestamp"][11:16],
            # media_product_type separa REELS de FEED mejor que media_type,
            # que a un reel le pone VIDEO igual que a un vídeo de feed viejo.
            "formato": p.get("media_product_type") or p.get("media_type", ""),
            "tipo_medio": p.get("media_type", ""),
            "alcance": alcance,
            "guardados": guardados,
            "compartidos": compartidos,
            # Las dos tasas son lo único comparable entre formatos: el alcance
            # bruto depende de cuánto empuje le dio Instagram ese día.
            "guardados_x_mil": round(guardados * 1000 / alcance, 2) if alcance else "",
            "compartidos_x_mil": round(compartidos * 1000 / alcance, 2) if alcance else "",
            "comentarios": met.get("comments", p.get("comments_count", "")),
            "likes": met.get("likes", p.get("like_count", "")),
            "interacciones": met.get("total_interactions", ""),
            "vistas": met.get("views", ""),
            "visitas_perfil": met.get("profile_visits", ""),
            "seguidores": met.get("follows", ""),
            # De milisegundos a segundos: en ms no se lee de un vistazo.
            "seg_medios": round(met["ig_reels_avg_watch_time"] / 1000, 1)
                          if met.get("ig_reels_avg_watch_time") else "",
            "seg_totales": round(met["ig_reels_video_view_total_time"] / 1000)
                           if met.get("ig_reels_video_view_total_time") else "",
            "permalink": p.get("permalink", ""),
            "inicio_caption": (p.get("caption") or "").replace("\n", " ")[:90],
            "metricas_caidas": " ".join(caidas),
        })
        print(f"  {n}/{len(posts)} {filas[-1]['fecha']} {filas[-1]['formato']}",
              file=sys.stderr)

    salida = os.environ.get("SALIDA", "insights.csv")
    with open(salida, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(filas[0]) if filas else ["vacio"])
        w.writeheader()
        w.writerows(filas)
    print(f"\n✓ {salida}: {len(filas)} filas"
          + (f", {sin_metricas} sin métricas" if sin_metricas else ""),
          file=sys.stderr)

    # El CSV también va al log, para poder leerlo sin bajar el artefacto.
    print(open(salida, encoding="utf-8").read())


if __name__ == "__main__":
    main()
