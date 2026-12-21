"""Robô do canal: autoriza, configura o canal e publica os episódios.

  python youtube_bot.py auth          # 1x: gera token.json a partir do client_secret.json
  python youtube_bot.py configurar    # descrição, palavras-chave, país, "feito para crianças", playlists, banner, marca d'água
  python youtube_bot.py publicar 1    # publica o próximo episódio pendente (+ o Short dele)
  python youtube_bot.py status
"""
import time, datetime, json, os, random, subprocess, sys
import motor, voz, voz_preparar
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

RAIZ = motor.RAIZ
ESCOPOS = ["https://www.googleapis.com/auth/youtube"]
SEGREDO = os.path.join(RAIZ, "client_secret.json")
TOKEN = os.path.join(RAIZ, "token.json")
PUBLICADOS = os.path.join(RAIZ, "conteudo", "publicados.json")
CANAL = json.load(open(os.path.join(RAIZ, "canal.json"), encoding="utf-8"))


def auth():
    os.environ.setdefault("OAUTHLIB_INSECURE_TRANSPORT", "1")  # redirect para localhost
    flow = Flow.from_client_secrets_file(SEGREDO, ESCOPOS, redirect_uri="http://localhost:8080/")
    url, _ = flow.authorization_url(access_type="offline", prompt="consent")
    print("1) Abra este link, entre com a conta DONA do canal e autorize:\n\n" + url)
    print("\n2) O navegador vai abrir uma página que NÃO carrega (localhost). Copie o endereço inteiro dela e cole aqui:")
    resposta = input("> ").strip()
    flow.fetch_token(authorization_response=resposta)
    open(TOKEN, "w").write(flow.credentials.to_json())
    print("ok: token.json salvo")


def cliente():
    cred = Credentials.from_authorized_user_file(TOKEN, ESCOPOS)
    if not cred.valid:
        cred.refresh(Request())
        open(TOKEN, "w").write(cred.to_json())
    return build("youtube", "v3", credentials=cred)


def playlists(yt):
    existentes, req = {}, yt.playlists().list(part="snippet", mine=True, maxResults=50)
    while req:
        r = req.execute()
        existentes.update({p["snippet"]["title"]: p["id"] for p in r["items"]})
        req = yt.playlists().list_next(req, r)
    return existentes


def configurar():
    yt = cliente()
    canal = yt.channels().list(part="brandingSettings,status", mine=True).execute()["items"][0]
    print("canal:", canal["id"], canal["brandingSettings"]["channel"].get("title"))
    b = canal["brandingSettings"]
    b["channel"].update({
        "description": CANAL["descricao"],
        "keywords": " ".join(f'"{k}"' if " " in k else k for k in CANAL["palavras_chave"]),
        "country": CANAL["pais"],
        "defaultLanguage": CANAL["idioma"],
    })
    banner = os.path.join(RAIZ, "assets", "banner.png")
    if os.path.exists(banner):
        r = yt.channelBanners().insert(media_body=MediaFileUpload(banner)).execute()
        b.setdefault("image", {})["bannerExternalUrl"] = r["url"]
    yt.channels().update(part="brandingSettings", body={"id": canal["id"], "brandingSettings": b}).execute()
    yt.channels().update(part="status", body={"id": canal["id"], "status": {
        "selfDeclaredMadeForKids": CANAL["feito_para_criancas"]}}).execute()
    print("ok: descrição, palavras-chave, país, idioma, banner e 'feito para crianças'")

    marca = os.path.join(RAIZ, "assets", "marca.png")
    if os.path.exists(marca):
        try:
            yt.watermarks().set(channelId=canal["id"], media_body=MediaFileUpload(marca), body={
                "timing": {"type": "offsetFromStart", "offsetMs": 0}, "position": {"type": "corner", "cornerPosition": "bottomRight"}}).execute()
            print("ok: marca d'água")
        except HttpError as e:
            print("aviso: marca d'água não aplicada:", e.reason)
        except ValueError:  # resposta vazia (204) quebra o httplib2; o envio já foi aceito
            print("ok: marca d'água")

    existentes = playlists(yt)
    for p in CANAL["playlists"]:
        if p["titulo"] not in existentes:
            yt.playlists().insert(part="snippet,status", body={
                "snippet": {"title": p["titulo"], "description": p["descricao"], "defaultLanguage": CANAL["idioma"]},
                "status": {"privacyStatus": "public"}}).execute()
            print("ok: playlist criada:", p["titulo"])


def descricao(ep, short=False):
    letra = ep.get("letra") or ""
    tags = " ".join("#" + t.replace(" ", "").replace("-", "") for t in ep["tags"][:3])
    return (f"{ep['titulo'].split('|')[0].strip()} 🎶\n\n"
            f"Cante junto com a Turminha do Bloquinho! Música infantil educativa para bebês e crianças de 1 a 5 anos.\n\n"
            f"🎵 LETRA:\n{letra}\n\n"
            f"🧱 Turminha do Bloquinho: vídeo novo todos os dias!\n"
            f"Música e animação originais. Conteúdo criado com auxílio de ferramentas digitais.\n\n"
            f"{tags} #musicainfantil {'#shorts' if short else '#desenhoinfantil'}")[:4900]


def enviar(yt, caminho, titulo, desc, tags, miniatura=None):
    corpo = {
        "snippet": {"title": titulo[:100], "description": desc, "tags": tags, "categoryId": "27",
                    "defaultLanguage": "pt-BR", "defaultAudioLanguage": "pt-BR"},
        "status": {"privacyStatus": "public", "selfDeclaredMadeForKids": True, "containsSyntheticMedia": False},
    }
    req = yt.videos().insert(part="snippet,status", body=corpo,
                             media_body=MediaFileUpload(caminho, chunksize=8 * 1024 * 1024, resumable=True))
    resp, falhas = None, 0
    while resp is None:
        try:
            _, resp = req.next_chunk()
        except (BrokenPipeError, ConnectionError, TimeoutError, OSError) as e:  # a conexão cai em envios longos: retoma
            falhas += 1
            if falhas > 10:
                raise
            print(f"aviso: envio interrompido ({e}); retomando {falhas}/10")
            time.sleep(10 * falhas)
        except HttpError as e:
            falhas += 1
            if e.resp.status < 500 or falhas > 10:
                raise
            time.sleep(10 * falhas)
    vid = resp["id"]
    if miniatura and os.path.exists(miniatura):
        try:
            yt.thumbnails().set(videoId=vid, media_body=MediaFileUpload(miniatura)).execute()
        except HttpError as e:
            print("aviso: miniatura não aplicada (verifique o telefone do canal):", e.reason)
    print("publicado:", titulo, "https://youtu.be/" + vid)
    return vid


ALVO_LONGO = 10 * 60  # vídeo diário com 10+ min: mais horas de exibição e, com 8+ min, anúncios no meio


def montar_longo(ep, cal, pub):
    """Música nova (2x) + músicas já publicadas, até passar de 10 min. Devolve o arquivo e os capítulos."""
    base = os.path.join(RAIZ, "saida", f"ep{ep['id']:02d}")
    nome = lambda e: e["titulo"].split("|")[0].strip()
    anteriores = [e for e in cal if str(e["id"]) in pub and e.get("letra") and "compila" not in e["tema"]]
    random.Random(ep["id"]).shuffle(anteriores)
    ordem, cap, total = [], [], 0.0
    for i, e in enumerate([ep, ep] + anteriores * 20):
        f = os.path.join(RAIZ, "saida", f"ep{e['id']:02d}.mp4")
        if not os.path.exists(f):
            motor.render(e)
        if e["id"] != ep["id"] and os.path.exists(f[:-4] + ".semvoz"):
            continue  # nunca coloca no vídeo uma música antiga sem voz
        if i < 2 + len(anteriores):
            cap.append((total, nome(e) + (" (de novo!)" if i == 1 else "")))
        ordem.append(f); total += duracao(f)
        if total >= ALVO_LONGO:
            break
    saida = base + "_longo.mp4"
    open(base + ".txt", "w").write("".join(f"file '{f}'\n" for f in ordem))
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0", "-i", base + ".txt",
                    "-c", "copy", saida], check=True)
    os.remove(base + ".txt")
    capitulos = "\n".join(f"{int(t // 60)}:{int(t % 60):02d} {n}" for t, n in cap)
    print(f"longo: {total / 60:.1f} min")
    return saida, capitulos


TRAD = os.path.join(RAIZ, "conteudo", "traducoes.json")
DESC_LOC = {
    "en": ("Sing along with the Little Block Gang! Educational nursery rhymes and kids songs for babies and "
           "toddlers (ages 1 to 5): colors, numbers, animals and good habits. New video every day! 🧱🎶\n\n"
           "#nurseryrhymes #kidssongs #toddlerlearning"),
    "es": ("¡Canta con la pandilla del Bloquecito! Canciones infantiles educativas para bebés y niños de 1 a 5 años: "
           "colores, números, animales y buenos hábitos. ¡Video nuevo todos los días! 🧱🎶\n\n"
           "#cancionesinfantiles #musicaparaniños #aprendiendo"),
}
SUFIXO_LONGO = {"en": " + More Nursery Rhymes", "es": " + Más Canciones Infantiles"}


def localizar(yt, vid, ep_id, tipo="longo"):
    """Título e descrição em inglês e espanhol: o YouTube mostra a versão no idioma de cada espectador."""
    trad = json.load(open(TRAD, encoding="utf-8")).get(str(ep_id))
    if not trad:
        return
    loc = {}
    for i, lang in enumerate(("en", "es")):
        t = trad[i]
        if tipo == "short":
            t += " #shorts"
        elif tipo == "longo" and len(t) + len(SUFIXO_LONGO[lang]) <= 100:
            t += SUFIXO_LONGO[lang]
        loc[lang] = {"title": t[:100], "description": t + "\n\n" + DESC_LOC[lang]}
    v = yt.videos().list(part="snippet", id=vid).execute()["items"][0]
    sn = v["snippet"]
    sn.setdefault("defaultLanguage", "pt-BR")
    yt.videos().update(part="snippet,localizations", body={"id": vid, "snippet": {
        "title": sn["title"], "description": sn["description"], "categoryId": sn["categoryId"],
        "tags": sn.get("tags", []), "defaultLanguage": sn["defaultLanguage"],
        "defaultAudioLanguage": "pt-BR"}, "localizations": loc}).execute()  # sem isto o YouTube troca o áudio para inglês


def publicar(qtd=1):
    yt = cliente()
    cal = json.load(open(motor.CAL, encoding="utf-8"))
    pub = json.load(open(PUBLICADOS)) if os.path.exists(PUBLICADOS) else {}
    lista_pl = playlists(yt)
    feitos = 0
    for ep in cal:
        if feitos >= qtd:
            break
        chave = str(ep["id"])
        if chave in pub or not (ep.get("letra") or "compila" in ep["tema"]):
            continue
        base = os.path.join(RAIZ, "saida", f"ep{ep['id']:02d}")
        if "compila" not in ep["tema"] and voz.disponivel():
            motivo = voz_preparar.garantir(ep)  # nunca publica episódio novo com voz ruim ou só com música
            if motivo:
                raise SystemExit(f"ep{ep['id']:02d} NÃO publicado: voz reprovada ({motivo})")
        if not os.path.exists(base + ".mp4"):
            if "compila" in ep["tema"]:
                motor.compilar(ep, cal, 60 if "ninar" in ep["tema"] else 30)
            else:
                motor.render(ep)
        if "compila" not in ep["tema"] and not os.path.exists(base + "_short.mp4"):
            motor.render(ep, vertical=True, limite=6)  # o Short pode faltar mesmo com o vídeo já pronto
        if "compila" not in ep["tema"] and voz.disponivel():
            for arq in (base + ".semvoz", base + "_short.semvoz"):
                if os.path.exists(arq):
                    raise SystemExit(f"ep{ep['id']:02d} NÃO publicado: a voz falhou na montagem ({os.path.basename(arq)})")
        if "compila" in ep["tema"]:
            vid = enviar(yt, base + ".mp4", ep["titulo"], descricao(ep), ep["tags"], base + ".jpg")
        else:
            arquivo, capitulos = montar_longo(ep, cal, pub)
            titulo = ep["titulo"].split("|")[0].strip() + " + Mais Músicas Infantis"
            if len(titulo) + 24 <= 100:
                titulo += " | Turminha do Bloquinho"
            desc = descricao(ep).replace("\n\n🎵 LETRA:", f"\n\n🎶 NESTE VÍDEO:\n{capitulos}\n\n🎵 LETRA:", 1)
            vid = enviar(yt, arquivo, titulo, desc, ep["tags"], base + ".jpg")
        if ep["playlist"] in lista_pl:
            yt.playlistItems().insert(part="snippet", body={"snippet": {
                "playlistId": lista_pl[ep["playlist"]], "resourceId": {"kind": "youtube#video", "videoId": vid}}}).execute()
        registro = {"video": vid}
        pub[chave] = registro
        json.dump(pub, open(PUBLICADOS, "w"), indent=2)  # grava já: o vídeo está no ar mesmo que algo abaixo falhe
        try:
            localizar(yt, vid, ep["id"], "simples" if "compila" in ep["tema"] else "longo")
        except Exception as e:
            print("aviso: traducoes nao aplicadas:", e)
        if os.path.exists(base + "_short.mp4"):
            titulo_s = ep["titulo"].split("|")[0].strip() + " #shorts"
            try:
                registro["short"] = enviar(yt, base + "_short.mp4", titulo_s, descricao(ep, True), ep["tags"])
                localizar(yt, registro["short"], ep["id"], "short")
            except Exception as e:
                print("aviso: short/traducao falhou:", e)
        pub[chave] = registro
        json.dump(pub, open(PUBLICADOS, "w"), indent=2)
        feitos += 1
    if not feitos:
        print("nada pendente: adicione novos episódios em conteudo/calendario.json")


TITULOS_COMP = [
    "{m} Minutos de Músicas Infantis 🎶 Compilação | Turminha do Bloquinho",
    "Músicas para Crianças {m} Min 🧱 Cores, Números e Animais | Turminha do Bloquinho",
    "Compilação Infantil {m} Minutos 🎵 Cante e Aprenda com o Bloquinho",
    "As Melhores Músicas Infantis 🌈 {m} Minutos | Turminha do Bloquinho",
]


def duracao(caminho):
    return float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                          "-of", "csv=p=0", caminho]).decode())


def compilacao_semanal():
    """Compilação nova (30 ou 60 min, alternando) com os episódios já publicados, em ordem sorteada."""
    semana = datetime.date.today().isocalendar()
    chave = f"comp-{semana[0]}-{semana[1]:02d}"
    pub = json.load(open(PUBLICADOS)) if os.path.exists(PUBLICADOS) else {}
    if chave in pub:
        print("compilação desta semana já publicada"); return
    cal = json.load(open(motor.CAL, encoding="utf-8"))
    eps = [e for e in cal if str(e["id"]) in pub and e.get("letra") and "compila" not in e["tema"]]
    if len(eps) < 6:
        print(f"só {len(eps)} episódios publicados; compilação começa com 6 ou mais"); return
    random.Random(semana[1]).shuffle(eps)
    minutos = 60 if semana[1] % 2 else 30
    ordem, total, cap = [], 0.0, []
    while total < minutos * 60:
        for e in eps:
            f = os.path.join(RAIZ, "saida", f"ep{e['id']:02d}.mp4")
            if not os.path.exists(f):
                motor.render(e)
            cap.append((total, e["titulo"].split("|")[0].strip()))
            ordem.append(f); total += duracao(f)
            if total >= minutos * 60:
                break
    base = os.path.join(RAIZ, "saida", chave)
    open(base + ".txt", "w").write("".join(f"file '{f}'\n" for f in ordem))
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0", "-i", base + ".txt",
                    "-c", "copy", base + ".mp4"], check=True)
    os.remove(base + ".txt")
    nuvens = [(0.1, 0.15, 0.7), (0.5, 0.25, 1.0), (0.8, 0.18, 0.6), (0.3, 0.3, 1.2)]
    motor.miniatura({"id": 0}, f"{minutos} Minutos Músicas", nuvens, base + ".jpg")
    capitulos = "\n".join(f"{int(t // 60)}:{int(t % 60):02d} {n}" for t, n in cap[:len(eps)])
    titulo = TITULOS_COMP[semana[1] % len(TITULOS_COMP)].format(m=minutos)
    desc = (f"{titulo.split('|')[0].strip()}\n\n{minutos} minutos de músicas infantis educativas para bebês e crianças "
            f"de 1 a 5 anos: cores, números, animais e bons hábitos com a Turminha do Bloquinho.\n\n"
            f"🎵 MÚSICAS:\n{capitulos}\n\n🧱 Vídeo novo todos os dias!\n\n#musicainfantil #turminhadobloquinho #desenhoinfantil")
    yt = cliente()
    vid = enviar(yt, base + ".mp4", titulo, desc[:4900], ["musica infantil", "compilacao infantil",
                 "turminha do bloquinho", "musicas para criancas"], base + ".jpg")
    pl = playlists(yt).get("⏱️ Compilações - 30 Minutos+")
    if pl:
        yt.playlistItems().insert(part="snippet", body={"snippet": {
            "playlistId": pl, "resourceId": {"kind": "youtube#video", "videoId": vid}}}).execute()
    pub[chave] = {"video": vid}
    json.dump(pub, open(PUBLICADOS, "w"), indent=2)


def status():
    cal = json.load(open(motor.CAL, encoding="utf-8"))
    pub = json.load(open(PUBLICADOS)) if os.path.exists(PUBLICADOS) else {}
    n = sum(1 for k in pub if k.isdigit())
    print(f"episódios: {len(cal)} | publicados: {n} | restam: {len(cal) - n} dias de conteúdo | compilações semanais: {len(pub) - n}")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    {"auth": auth, "configurar": configurar, "status": status, "compilacao": compilacao_semanal,
     "publicar": lambda: publicar(int(sys.argv[2]) if len(sys.argv) > 2 else 1)}[cmd]()
