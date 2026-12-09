#!/usr/bin/env python3
"""Canjea el código de OAuth de Instagram por un token, DESDE GITHUB.

Por qué aquí y no en la Mac: la red de Criso bloquea Instagram con Cisco
Umbrella (api.instagram.com resuelve a 146.112.61.104, el sumidero de
Umbrella, y el handshake TLS muere). El bloqueo va y viene: el 9 dic 2026
estuvo abierto por la mañana y cerrado a mediodía. El runner de GitHub no
tiene ese filtro, igual que ya publica desde aquí por la misma razón.

El código de OAuth dura UNA HORA y UN SOLO USO. Llega como secret IG_CODE
para que no quede escrito en la pantalla del workflow (los inputs de
workflow_dispatch sí se ven, y este repo es público).

Deja puestos IG_TOKEN e IG_USER_ID (secrets) y IG_TOKEN_EXPIRA (variable),
borra IG_CODE para que no quede un código muerto dando vueltas, y FALLA si
el token sale sin permiso de publicar, que es el error que no se nota hasta
que el post no sale.
"""
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import requests

REPO = os.environ["GITHUB_REPOSITORY"]


def gh(*a, entrada=None):
    subprocess.run(["gh", *a, "--repo", REPO], input=entrada, text=True,
                   check=True, capture_output=True)


def main():
    code = os.environ.get("IG_CODE", "").strip()
    app = os.environ.get("IG_APP_ID", "").strip()
    secreto = os.environ.get("IG_APP_SECRET", "").strip()
    redirect = os.environ.get("IG_REDIRECT", "").strip()
    faltan = [n for n, v in (("IG_CODE", code), ("IG_APP_ID", app),
                             ("IG_APP_SECRET", secreto), ("IG_REDIRECT", redirect)) if not v]
    if faltan:
        sys.exit("faltan: " + ", ".join(faltan))
    if not os.environ.get("GH_TOKEN"):
        sys.exit("falta GH_PAT: sin él no se puede guardar el token")
    if code.startswith("http"):
        sys.exit("IG_CODE trae una URL entera, no el código. Pon solo lo que "
                 "va detrás de «code=» y antes de cualquier «#».")

    # código -> token corto (1 hora)
    r = requests.post("https://api.instagram.com/oauth/access_token", timeout=60, data={
        "client_id": app, "client_secret": secreto, "grant_type": "authorization_code",
        "redirect_uri": redirect, "code": code})
    j = r.json()
    j = j["data"][0] if isinstance(j.get("data"), list) and j["data"] else j
    if r.status_code != 200 or "access_token" not in j:
        sys.exit(f"Instagram no dio el token ({r.status_code}): "
                 f"{j.get('error_message') or json.dumps(j, ensure_ascii=False)}\n"
                 "El código vale una hora y un solo uso: saca uno nuevo y repite.")
    print(f"::add-mask::{j['access_token']}")

    permisos = j.get("permissions", "")
    permisos = permisos if isinstance(permisos, list) else str(permisos).split(",")
    permisos = [p.strip() for p in permisos if p.strip()]
    print("  permisos del token: " + (", ".join(permisos) or "(Instagram no los listó)"))
    if permisos and "instagram_business_content_publish" not in permisos:
        sys.exit("El token salió SIN instagram_business_content_publish. No sirve "
                 "para publicar. Revisa los permisos de la app y repite el login.")

    # token corto -> token largo (60 días)
    r = requests.get("https://graph.instagram.com/access_token", timeout=60, params={
        "grant_type": "ig_exchange_token", "client_secret": secreto,
        "access_token": j["access_token"]})
    largo = r.json()
    if r.status_code != 200 or "access_token" not in largo:
        sys.exit(f"no se pudo alargar el token ({r.status_code}): "
                 f"{json.dumps(largo, ensure_ascii=False)}")
    tok = largo["access_token"]
    print(f"::add-mask::{tok}")
    expira = (datetime.now(timezone.utc)
              + timedelta(seconds=int(largo.get("expires_in", 5184000)))).isoformat(
        timespec="seconds")

    yo = requests.get("https://graph.instagram.com/me", timeout=60, params={
        "fields": "user_id,username", "access_token": tok}).json()
    uid = str(yo.get("user_id") or "")

    gh("secret", "set", "IG_TOKEN", entrada=tok)
    if uid:
        gh("secret", "set", "IG_USER_ID", entrada=uid)
    # La fecha va a un archivo del repo, NO a una variable de GitHub: escribir
    # variables pide un permiso que el GH_PAT de Criso no tiene, y el 9 dic 2026
    # petó justo aquí, después de haber guardado ya el token.
    import pathlib
    pathlib.Path("TOKEN_EXPIRA.txt").write_text(expira + "\n")
    for cmd in (["git", "add", "TOKEN_EXPIRA.txt"],
                ["git", "-c", "user.name=ig-cola",
                 "-c", "user.email=ig-cola@users.noreply.github.com",
                 "commit", "-m", f"token nuevo, vale hasta {expira[:10]}"],
                ["git", "push"]):
        subprocess.run(cmd, check=True, capture_output=True)
    try:
        gh("secret", "delete", "IG_CODE")      # un código gastado no se guarda
    except subprocess.CalledProcessError:
        print("  (no se pudo borrar IG_CODE; bórralo a mano)")

    print(f"\n  ✓ token de @{yo.get('username', '?')} guardado, vale hasta {expira[:10]}")
    print("  Ahora: python3 publicar_instagram.py prueba <fecha>")


if __name__ == "__main__":
    main()
