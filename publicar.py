#!/usr/bin/env python3
"""Publica en Instagram lo que toque en la ranura de ahora. Lo corre GitHub
Actions (.github/workflows/publicar.yml), no la Mac: así sale aunque la Mac
esté apagada.

DOS RANURAS AL DÍA, desde el 9 dic 2026. La carpeta de la cola lleva la hora
pegada cuando no es la de la mañana:

    cola/2026-12-10         → sale a las 7:00 de RD  (como siempre)
    cola/2026-12-10-19      → sale a las 19:00 de RD

Lo de la mañana NO cambió de nombre a propósito: las entradas viejas y las que
se encolen sin `--hora` se siguen llamando igual y salen igual. Hizo falta una
ranura de tarde porque el 10 dic 2026 había un reel de mañana y un carrusel que
Criso quiso de noche, y una carpeta por fecha solo daba para uno.

La API de Instagram no programa: publica en el momento en que se la llama. Por
eso cada ranura arranca una hora antes y este script espera hasta la hora en
punto (GitHub suele disparar los cron con retraso, nunca antes).

NADA SALE SIN LA APROBACIÓN DE CRISO. Las reglas, en este orden:
  1. Si no existe cola/<hoy>/, no hace nada y sale en verde.
  2. Si ya tiene PUBLICADO.json, no hace nada: relanzarlo no duplica el post.
  3. Si no tiene APROBADO.json, no publica: está pendiente de aprobación.
  4. Si tiene APROBADO.json pero la huella no coincide con las fotos y el
     caption de ahora, FALLA a propósito, para que GitHub avise por correo:
     alguien tocó la entrada después de que Criso la aprobara.

Modo prueba (PRUEBA=true): hace todo menos el media_publish. Los contenedores
que crea no se publican y Meta los borra solos a las 24 horas.

Las fotos no se suben a Instagram: la API solo acepta URLs públicas que Meta
descarga. Se sirven desde jsDelivr fijadas al commit, así una foto no puede
cambiar entre la comprobación y la publicación.
"""
import hashlib
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

RAIZ = Path(__file__).resolve().parent
COLA = RAIZ / "cola"
RD = timezone(timedelta(hours=-4))       # Santo Domingo, sin horario de verano
HORA_MANANA = 7                          # la ranura sin hora en el nombre
# Ventana de cada ranura. El «después» es ancho a propósito: el 12 sep 2026
# GitHub lanzó un cron tres horas tarde, y antes de haber dos ranuras el script
# publicaba igual por tarde que fuera. Con 8 h sigue haciéndolo y aun así no se
# toca con la otra ranura, que está a 12 h: la mañana coge de 4:00 a 15:00 y la
# tarde de 16:00 en adelante.
VENTANA_ANTES = 3 * 3600
VENTANA_DESPUES = 8 * 3600
API = "https://graph.instagram.com"
# Sin version en la URL, Meta sirve la version por defecto de la app, que es
# vieja, y los parametros nuevos no existen alli: no da error, simplemente los
# tira. El 13 dic 2026 el cap 4 salio como reel NORMAL por esto, con
# trial_params mandado y aceptado sin una queja.
#
# La version fija se usa SOLO donde hace falta, que hoy es el contenedor de un
# trial. Todo lo demas sigue sin version y por tanto igual que siempre: el
# carrusel y los reels normales llevan meses publicando bien y no se tocan en
# semana de lanzamiento por un parametro que no usan.
API_VER = "v27.0"                        # la version que documenta trial reels
API_FIJA = f"https://graph.instagram.com/{API_VER}"
AVISO_DIAS = 7                           # falla si al token le queda menos


# ---------------------------------------------------------------- la cola
def fotos(d: Path):
    """Las láminas en orden: 1.jpg, 2.jpg, ... 10.jpg (orden numérico, no de texto)."""
    return sorted(d.glob("*.jpg"), key=lambda p: int(p.stem))


def video(d: Path):
    """La ficha del reel, o None si la entrada es un carrusel.

    El mp4 NO vive en el repo: pesa 40-70 MB y en git se queda para siempre.
    Vive como asset de una release y aquí solo queda su URL y su sha256. El
    sha256 es lo que hace que la aprobación siga valiendo: antes de darle la
    URL a Meta se descarga y se comprueba que los bytes son los que Criso
    aprobó, no otros que alguien subiera encima con el mismo nombre.
    """
    f = d / "video.json"
    return json.loads(f.read_text()) if f.exists() else None


def huella(d: Path) -> str:
    """Huella de lo que se aprobó: cada foto con su nombre, y el caption.

    La usa también publicar_instagram.py (la importa de aquí), así que aprobar
    y comprobar calculan exactamente lo mismo.
    """
    h = hashlib.sha256()
    for f in fotos(d):
        h.update(f.name.encode())
        h.update(f.read_bytes())
    v = d / "video.json"
    if v.exists():
        h.update(v.read_bytes())          # lleva dentro el sha256 del mp4
    h.update((d / "caption.txt").read_bytes())
    c = d / "comentario.txt"
    if c.exists():                       # las entradas sin comentario no cambian
        h.update(c.read_bytes())
    return h.hexdigest()


def estado(d: Path) -> str:
    if (d / "PUBLICADO.json").exists():
        return "publicado"
    ap = d / "APROBADO.json"
    if not ap.exists():
        return "pendiente"
    if json.loads(ap.read_text())["huella"] != huella(d):
        return "cambiado"
    return "aprobado"


# ------------------------------------------------------------- instagram
def _crudo(metodo, ruta, _json=False, _ver=False, **datos):
    """La llamada pelada: devuelve (codigo, respuesta) y NO corta el proceso.

    `_json` manda un cuerpo JSON de verdad en vez de un formulario. Hace falta
    para `trial_params`, que es un objeto anidado: en un formulario se pierde.
    `_ver` usa la version fija de la API en vez de la que sirva Meta por
    defecto. Solo lo pide el trial.
    """
    import requests
    token = os.environ["IG_TOKEN"]
    url = f"{API_FIJA if _ver else API}/{ruta}"
    if metodo == "GET":
        r = requests.get(url, params={**datos, "access_token": token}, timeout=60)
    elif _json:
        r = requests.post(url, params={"access_token": token}, json=datos,
                          timeout=60)
    else:
        r = requests.post(url, data={**datos, "access_token": token}, timeout=60)
    try:
        return r.status_code, r.json()
    except ValueError:
        return r.status_code, {"texto": r.text[:300]}


def _pedir(metodo, ruta, _json=False, _ver=False, **datos):
    codigo, j = _crudo(metodo, ruta, _json=_json, _ver=_ver, **datos)
    if codigo != 200 or "error" in j:
        # nunca imprimir el token
        sys.exit(f"Instagram rechazó {metodo} {ruta.split('?')[0]} "
                 f"({codigo}): {json.dumps(j, ensure_ascii=False)}")
    return j


def urls_publicas(ranura, lista):
    """URLs de jsDelivr fijadas al commit, comprobadas una por una.

    Si jsDelivr no responde, prueba con raw.githubusercontent.com. Antes de darle
    una URL a Meta se comprueba que devuelve 200 y un JPEG de verdad, porque si
    falla la descarga Meta solo dice «media download has failed».
    """
    import subprocess
    import requests
    repo = os.environ["GITHUB_REPOSITORY"]
    # El commit que hay de verdad en disco, no GITHUB_SHA: el workflow hace
    # checkout de la punta de la rama, que puede ser más nueva que el disparo.
    sha = subprocess.run(["git", "-C", str(RAIZ), "rev-parse", "HEAD"],
                         capture_output=True, text=True).stdout.strip() \
        or os.environ["GITHUB_SHA"]
    bases = [f"https://cdn.jsdelivr.net/gh/{repo}@{sha}/cola/{ranura}",
             f"https://raw.githubusercontent.com/{repo}/{sha}/cola/{ranura}"]
    salida = []
    for f in lista:
        buena = None
        for base in bases:
            url = f"{base}/{f.name}"
            for intento in range(4):
                try:
                    r = requests.get(url, timeout=30)
                    tipo = r.headers.get("Content-Type", "")
                    if r.status_code == 200 and tipo.startswith("image/jpeg") \
                            and r.content == f.read_bytes():
                        buena = url
                        break
                except requests.RequestException:
                    pass
                time.sleep(5 * (intento + 1))
            if buena:
                break
        if not buena:
            sys.exit(f"ninguna URL pública sirve {f.name} bien; no se llama a Meta")
        salida.append(buena)
        print(f"  ✓ {f.name} → {buena}")
    return salida


def url_video(v):
    """Comprueba el asset de la release antes de enseñárselo a Meta.

    Mismo criterio que con las fotos: si la descarga falla, Meta solo dice
    «media download has failed» y no hay forma de saber por qué. Aquí se baja
    entero y se compara el sha256 con el que se aprobó.
    """
    import requests
    for clave, nombre in (("url", "el video"), ("cover_url", "la portada")):
        url = v.get(clave)
        if not url:
            continue
        esperado = v["sha256"] if clave == "url" else v.get("cover_sha256")
        bien = False
        for intento in range(4):
            try:
                r = requests.get(url, timeout=300)
                if r.status_code == 200:
                    real = hashlib.sha256(r.content).hexdigest()
                    if esperado and real != esperado:
                        sys.exit(f"{nombre} que hay colgado NO es el aprobado "
                                 f"(sha256 {real[:12]} contra {esperado[:12]}). "
                                 "No se llama a Meta.")
                    bien = True
                    break
            except requests.RequestException:
                pass
            time.sleep(5 * (intento + 1))
        if not bien:
            sys.exit(f"no se pudo descargar {nombre} desde {url}; no se llama a Meta")
        print(f"  ✓ {nombre} comprobado ({len(r.content)/1e6:.1f} MB)")
    return v["url"], v.get("cover_url")


def partir(ranura: str):
    """El nombre de la carpeta, en fecha, hora y minuto.

      «2026-12-10»      → (fecha, 7, 0)    la de la mañana, sin hora detrás
      «2026-12-10-19»   → (fecha, 19, 0)   hora en punto, dos dígitos
      «2026-12-10-2130» → (fecha, 21, 30)  con minutos, cuatro dígitos

    Los minutos se abrieron el 13 dic 2026: Criso pidió un reel «a las 9:30»
    y hasta entonces solo cabían horas en punto.
    """
    trozos = ranura.split("-")
    if len(trozos) == 4:
        cola = trozos[3]
        if len(cola) == 4:
            return "-".join(trozos[:3]), int(cola[:2]), int(cola[2:])
        return "-".join(trozos[:3]), int(cola), 0
    return ranura, HORA_MANANA, 0


def cuando(ranura: str) -> datetime:
    fecha, hora, minuto = partir(ranura)
    return datetime.strptime(fecha, "%Y-%m-%d").replace(
        hour=hora, minute=minuto, tzinfo=RD)


def esperar_hasta(ranura):
    objetivo = cuando(ranura)
    falta = (objetivo - datetime.now(RD)).total_seconds()
    if falta > 2 * 3600:
        sys.exit(f"faltan {falta/3600:.1f} h para las {objetivo:%H:%M}; "
                 "demasiado pronto, no se espera tanto")
    if falta > 0:
        print(f"  esperando {falta/60:.0f} min hasta las {objetivo:%H:%M} (RD)…")
        time.sleep(falta)


def ranura_de_ahora():
    """La carpeta de la cola que le toca a ESTE disparo.

    Mira todas las carpetas del día y coge la que caiga en la ventana de ahora.
    Así el cron de la mañana no se lleva por delante la entrada de la tarde
    (se saldría por «demasiado pronto» y el día entero quedaría sin publicar).
    """
    ahora = datetime.now(RD)
    hoy = ahora.strftime("%Y-%m-%d")
    candidatas = []
    for d in sorted(COLA.glob(f"{hoy}*")):
        if not d.is_dir():
            continue
        falta = (cuando(d.name) - ahora).total_seconds()
        if -VENTANA_DESPUES <= falta <= VENTANA_ANTES:
            candidatas.append((abs(falta), d.name))
    return min(candidatas)[1] if candidatas else None


EXPIRA = RAIZ / "TOKEN_EXPIRA.txt"


def expira_leer():
    """Cuándo caduca el token.

    Vive en un archivo del repo y no en una variable de GitHub a propósito:
    escribir variables pide un permiso extra en el GH_PAT que el de Criso no
    tiene, y el 9 dic 2026 eso hizo petar el canje DESPUÉS de haber guardado
    ya el token. Commitearlo usa el push que el workflow hace igualmente para
    la cola y el latido, así que no pide nada nuevo. La variable se sigue
    leyendo como respaldo, por si quedó de antes.
    """
    if EXPIRA.exists():
        t = EXPIRA.read_text().strip()
        if t:
            return t
    return os.environ.get("IG_TOKEN_EXPIRA", "").strip()


def expira_guardar(cuando: str):
    EXPIRA.write_text(cuando + "\n")
    os.environ["IG_TOKEN_EXPIRA"] = cuando


def renovar():
    """Renueva el token (dura 60 días) y lo guarda de vuelta en GitHub.

    Con Instagram Login el token NO se renueva solo por usarlo: hay que pedirlo
    con refresh_access_token, y si pasan 60 días sin hacerlo muere y toca volver
    a sacarlo a mano. Se renueva cuando ya lleva 10 días puesto (Meta exige al
    menos 24 horas) y se escribe con `gh`, que para tocar los secrets necesita
    el GH_PAT (un token fino, solo para este repo). Sin él, no se renueva y el
    aviso de caducidad de token_vigente() es lo que queda.
    """
    import subprocess
    import requests
    exp = expira_leer()
    ahora = datetime.now(timezone.utc)
    if exp and (datetime.fromisoformat(exp) - ahora).days > 50:
        return
    if not os.environ.get("GH_TOKEN"):
        # Esto NO es una nota al pie: sin GH_PAT el token muere a los 60 días
        # y la cola deja de publicar en silencio. Es exactamente lo que pasó
        # entre septiembre y noviembre de 2026.
        print("::warning title=Falta GH_PAT::El token de Instagram NO se puede "
              "renovar solo y morirá a los 60 días. Crea un PAT fino para este "
              "repo, con «Secrets: Read and write») y guárdalo como GH_PAT.")
        return
    r = requests.get(f"{API}/refresh_access_token", timeout=60, params={
        "grant_type": "ig_refresh_token", "access_token": os.environ["IG_TOKEN"]})
    j = r.json()
    if r.status_code != 200 or "access_token" not in j:
        print(f"  ✗ no se pudo renovar el token ({r.status_code}): "
              f"{json.dumps(j.get('error', j), ensure_ascii=False)}")
        return
    nuevo = j["access_token"]
    print(f"::add-mask::{nuevo}")          # que no salga nunca en el log
    expira = (ahora + timedelta(seconds=int(j.get("expires_in", 5184000)))).isoformat(
        timespec="seconds")
    repo = os.environ["GITHUB_REPOSITORY"]
    subprocess.run(["gh", "secret", "set", "IG_TOKEN", "--repo", repo],
                   input=nuevo, text=True, check=True, capture_output=True)
    os.environ["IG_TOKEN"] = nuevo
    expira_guardar(expira)           # al archivo: el push del workflow lo sube
    print(f"  ✓ token renovado, vale hasta {expira[:10]}")


def quien_soy():
    """Comprueba el token contra Instagram y devuelve el id de la cuenta."""
    j = _pedir("GET", "me", fields="user_id,username")
    print(f"  cuenta: @{j.get('username')} ({j.get('user_id')})")
    return str(j.get("user_id") or "")


def token_vigente():
    exp = expira_leer()
    if not exp:
        print("  (sin fecha de caducidad: no se puede avisar)")
        return
    quedan = (datetime.fromisoformat(exp) - datetime.now(timezone.utc)).days
    if quedan < AVISO_DIAS:
        sys.exit(f"al token de Instagram le quedan {quedan} días. Renuévalo: "
                 "python3 pipeline/publicar_instagram.py token")
    print(f"  token vigente, le quedan {quedan} días")


def publicar(d: Path, ranura, prueba, uid):
    caption = (d / "caption.txt").read_text().strip()
    v = video(d)
    if v:
        return publicar_reel(d, ranura, prueba, uid, caption, v)

    lista = fotos(d)
    urls = urls_publicas(ranura, lista)

    hijos = []
    for f, url in zip(lista, urls):
        hijos.append(_pedir("POST", f"{uid}/media", image_url=url,
                            is_carousel_item="true")["id"])
    padre = _pedir("POST", f"{uid}/media", media_type="CAROUSEL",
                   children=",".join(hijos), caption=caption)["id"]
    print(f"  contenedor del carrusel: {padre} ({len(hijos)} láminas)")

    for _ in range(30):                   # hasta 5 minutos
        st = _pedir("GET", padre, fields="status_code")["status_code"]
        if st == "FINISHED":
            break
        if st in ("ERROR", "EXPIRED"):
            sys.exit(f"el contenedor quedó en {st}")
        time.sleep(10)
    else:
        sys.exit("el contenedor no llegó a FINISHED en 5 minutos")
    print("  contenedor listo (FINISHED)")

    if prueba:
        print("  PRUEBA: todo bien hasta aquí. No se publica nada.")
        return

    esperar_hasta(ranura)
    mid = _pedir("POST", f"{uid}/media_publish", creation_id=padre)["id"]
    # PUBLICADO.json se escribe YA, antes de pedir nada más: si lo que sigue
    # fallara y el archivo no existiera, relanzar el job publicaría dos veces.
    registro = {"media_id": mid,
                "publicado": datetime.now(RD).isoformat(timespec="seconds")}
    (d / "PUBLICADO.json").write_text(json.dumps(registro, indent=2) + "\n")
    try:
        registro["permalink"] = _pedir("GET", mid, fields="permalink").get("permalink", "")
        (d / "PUBLICADO.json").write_text(json.dumps(registro, indent=2) + "\n")
    except SystemExit as e:
        print(f"  (publicado, pero no se pudo leer el enlace: {e})")
    print(f"  ✓ PUBLICADO {registro.get('permalink', mid)}")
    comentar(d, mid)


def comentar(d: Path, mid: str):
    """Deja el primer comentario puesto, si la entrada trae uno.

    NO lo fija: la API de Instagram no tiene ningún campo para fijar un
    comentario, en ningún endpoint. Lo comprobé en su documentación el 9 dic
    2026 (nodo IG Comment: from, hidden, id, like_count, media, parent_id,
    replies, text, timestamp, user, username; ninguno sirve). Fijarlo es un
    toque a mano desde el teléfono. Lo que gana publicándolo aquí es que el
    comentario está desde el segundo uno y no hay que escribirlo medio dormido.

    Si falla, NO se cae: el reel ya está publicado y perderlo por un comentario
    sería absurdo. Se avisa y punto.
    """
    f = d / "comentario.txt"
    if not f.exists():
        return
    texto = f.read_text().strip()
    if not texto:
        return
    try:
        cid = _pedir("POST", f"{mid}/comments", message=texto)["id"]
    except SystemExit as e:
        print(f"::warning title=Comentario no publicado::{e}")
        return
    # Queda anotado en PUBLICADO.json para que se sepa que ya está puesto. Sin
    # esta marca no habría forma de distinguir «no lleva comentario» de «falló
    # al ponerlo», y un relanzamiento escribiría el mismo comentario dos veces.
    reg = d / "PUBLICADO.json"
    if reg.exists():
        datos = json.loads(reg.read_text())
        datos["comentario_id"] = cid
        reg.write_text(json.dumps(datos, indent=2) + "\n")
    print(f"  ✓ comentario puesto ({cid}). FÍJALO A MANO desde la app: "
          "la API no puede.")


def comprobar_trial(uid, url):
    """Se asegura de que esta API entiende trial_params ANTES de publicar.

    El fallo que esto evita es el peor que tiene Meta: cuando la version de la
    API no conoce un parametro, no protesta. Se lo traga, publica un reel
    normal y el log dice que todo fue bien. Asi salio el cap 4 el 13 dic 2026.

    La prueba es mandar a proposito una estrategia que NO existe:
      · si Meta contesta con error, valida el enum, o sea que lo entiende
      · si lo acepta tan tranquilo, lo esta ignorando y hay que parar
    El contenedor de la prueba no se publica y Meta lo caduca solo en 24 h.
    """
    codigo, j = _crudo("POST", f"{uid}/media", _json=True, _ver=True,
                       media_type="REELS", video_url=url,
                       trial_params={"graduation_strategy": "NO_EXISTE_ADREDE"})
    if codigo != 200 or "error" in j:
        print("  trial_params: la API lo valida, seguimos")
        return
    sys.exit(
        f"ESTA API SE TRAGA trial_params SIN ENTENDERLO (dio {j.get('id')}).\n"
        f"Publicar ahora sacaria un reel NORMAL que verian sus seguidores, que\n"
        f"es justo lo que no se quiere. Revisa API_VER, ahora {API_VER}.")


def publicar_reel(d: Path, ranura, prueba, uid, caption, v):
    """Un reel: un solo contenedor, sin hijos.

    Dos diferencias con el carrusel, y las dos muerden:
    · Meta TRANSCODIFICA el video, así que el contenedor tarda minutos, no
      segundos. Con los 5 minutos del carrusel se quedaba corto; aquí son 12.
    · La portada va en `cover_url`. Sin ella Instagram elige el cuadro que le
      da la gana, que en estos reels suele ser Criso con los ojos a medio
      cerrar. `share_to_feed` lo deja también en el perfil, no solo en reels.
    """
    url, cover = url_video(v)
    datos = {"media_type": "REELS", "video_url": url, "caption": caption,
             "share_to_feed": "true"}
    if cover:
        datos["cover_url"] = cover
    # TRIAL REEL. Con trial_params el reel se ensena primero a quien NO sigue la
    # cuenta, y los seguidores no lo ven hasta que se gradua. graduation_strategy:
    #   MANUAL         · lo gradua Criso a mano desde la app si funciona
    #   SS_PERFORMANCE · Instagram lo gradua solo si rinde
    # Va como OBJETO anidado y en un cuerpo JSON, que es como lo documenta Meta.
    # Metido como texto dentro de un formulario no llega.
    trial = v.get("trial")
    if trial:
        comprobar_trial(uid, url)
        datos["trial_params"] = {
            "graduation_strategy": trial.get("graduation_strategy", "MANUAL")}
        # share_to_feed se quita: un trial no esta en el perfil hasta graduarse.
        # La documentacion no dice que choquen, es criterio nuestro.
        datos.pop("share_to_feed", None)
        datos["_json"] = True
        datos["_ver"] = True
    cont = _pedir("POST", f"{uid}/media", **datos)["id"]
    print(f"  contenedor del reel: {cont} ({v.get('dur', '?')} s)"
          + (f" · TRIAL ({trial.get('graduation_strategy', 'MANUAL')})" if trial else ""))

    for i in range(72):                   # hasta 12 minutos
        st = _pedir("GET", cont, fields="status_code")["status_code"]
        if st == "FINISHED":
            break
        if st in ("ERROR", "EXPIRED"):
            sys.exit(f"el contenedor quedó en {st}")
        if i and i % 6 == 0:
            print(f"  … {st}, {i*10//60} min")
        time.sleep(10)
    else:
        sys.exit("el contenedor no llegó a FINISHED en 12 minutos")
    print("  contenedor listo (FINISHED)")

    if prueba:
        print("  PRUEBA: todo bien hasta aquí. No se publica nada.")
        return

    esperar_hasta(ranura)
    mid = _pedir("POST", f"{uid}/media_publish", creation_id=cont)["id"]
    registro = {"media_id": mid, "tipo": "reel",
                "publicado": datetime.now(RD).isoformat(timespec="seconds")}
    (d / "PUBLICADO.json").write_text(json.dumps(registro, indent=2) + "\n")
    try:
        registro["permalink"] = _pedir("GET", mid, fields="permalink").get("permalink", "")
        (d / "PUBLICADO.json").write_text(json.dumps(registro, indent=2) + "\n")
    except SystemExit as e:
        print(f"  (publicado, pero no se pudo leer el enlace: {e})")
    print(f"  ✓ PUBLICADO {registro.get('permalink', mid)}")
    # Esta línea faltaba. Los carruseles dejaban su comentario puesto desde el
    # primer día y los reels no: el del capítulo 2 salió el 10 dic 2026 a las
    # 7:18 sin su «¿En qué parte lo dejaste tú?», y Criso lo tuvo que escribir a
    # mano. La vía del reel se añadió el 9 dic y se quedó sin esta llamada.
    comentar(d, mid)


def latido():
    """Un commit cada 20 días para que GitHub no apague el cron.

    GitHub desactiva los cron de un repo que pasa 60 días sin commits, y no
    avisa. Pasó: el último commit fue el 13 sep 2026, el cron se apagó el 12
    nov y con él dejó de correr renovar(), así que el token también murió. Dos
    fallos el mismo día por la misma causa. Publicar ya hace commit, pero solo
    cuando hay algo que publicar; esto late aunque la cola esté vacía.
    """
    f = RAIZ / "LATIDO.txt"
    hoy = datetime.now(RD).date()
    if f.exists():
        try:
            if (hoy - datetime.strptime(f.read_text().split()[0], "%Y-%m-%d").date()).days < 20:
                return
        except (ValueError, IndexError):
            pass
    f.write_text(f"{hoy} · el cron sigue vivo; esto evita que GitHub lo apague\n")
    print("  latido escrito (el cron no se apagará por inactividad)")


def main():
    prueba = os.environ.get("PRUEBA", "").lower() == "true"
    ranura = os.environ.get("FECHA", "").strip() or ranura_de_ahora()
    print(f"cola/{ranura or '(nada en esta ranura)'} · "
          f"{'PRUEBA' if prueba else 'de verdad'}")
    d = COLA / ranura if ranura else None

    # Todos los días, haya post o no: así el token no se muere en una semana
    # sin publicaciones.
    renovar()
    latido()
    if prueba:
        quien_soy()

    if d is None or not d.is_dir():
        print("  no hay nada en la cola para esta ranura")
        return
    e = estado(d)
    if e == "publicado":
        # media_publish NO se vuelve a llamar nunca: el post ya existe. Lo
        # único que puede quedar pendiente es el primer comentario, que el 10
        # dic 2026 se quedó sin poner en el reel del capítulo 2 por un fallo
        # del código. Rematarlo aquí evita tener que escribirlo a mano.
        datos = json.loads((d / "PUBLICADO.json").read_text())
        if not (d / "comentario.txt").exists() or datos.get("comentario_id"):
            print("  ya estaba publicado; no se repite")
            return
        print("  ya estaba publicado, pero le falta el primer comentario")
        if prueba:
            print("  PRUEBA: no se escribe nada")
            return
        token_vigente()
        comentar(d, datos["media_id"])
        return
    if e == "cambiado":
        sys.exit("la entrada cambió después de aprobarse (la huella no coincide). "
                 "No sale. Hay que volver a aprobarla.")
    if e == "pendiente" and not prueba:
        print("  pendiente de aprobación de Criso: no sale")
        return
    if e == "pendiente":
        print("  pendiente de aprobación (en prueba se revisa igual, sin publicar)")

    token_vigente()
    uid = os.environ.get("IG_USER_ID", "").strip() or quien_soy()
    publicar(d, ranura, prueba, uid)


if __name__ == "__main__":
    main()
