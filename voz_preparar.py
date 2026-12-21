"""Gera e confere a voz dos próximos episódios ANTES do dia de publicar.

Uso:  python voz_preparar.py 45 58          # gera o que falta e confere
      python voz_preparar.py 45 58 --so-conferir
Cada voz aprovada fica em voz/epXX_gemini.wav (o robô diário usa esse arquivo e não chama a API de novo).
Voz reprovada é apagada e pedida de novo (até 3 vezes); se continuar ruim, o script termina com erro
e lista o episódio, para a letra ser ajustada antes do dia dele.
"""
import base64, difflib, json, os, re, sys, time, unicodedata, urllib.error, urllib.request
import numpy as np
import motor, voz

SR = motor.SR
SLOT = motor.LINHA_BEATS * motor.BEAT       # tempo de cada verso na tela
MAX_VERSO = (SLOT - 0.3) * 1.6               # acima disso nem acelerando cabe

MODELOS_TEXTO = ["gemini-3.8-flash", "gemini-flash-latest", "gemini-flash-lite-latest", "gemini-2.5-flash-lite"]
# o primeiro que responder transcreve a voz; 503/429 = espera e tenta de novo


def _palavras(texto):
    texto = unicodedata.normalize("NFD", texto.lower())
    texto = "".join(c for c in texto if unicodedata.category(c) != "Mn")
    nums = "zero um dois tres quatro cinco seis sete oito nove dez".split()
    return [nums[int(w)] if w.isdigit() and int(w) <= 10 else w for w in re.findall(r"[a-z0-9]+", texto)]


def parecido(fala, letra):
    """0 a 1: quanto a fala transcrita bate com a letra, palavra por palavra."""
    return difflib.SequenceMatcher(None, _palavras(fala), _palavras(letra)).ratio()


def transcrever(cache, pedido="Transcreva exatamente o que é falado neste áudio, em português. Responda só com o texto falado."):
    """Texto do que a voz fala, ou None se nenhum modelo respondeu (aí vale só a conferência do áudio)."""
    corpo = {"contents": [{"parts": [
        {"inlineData": {"mimeType": "audio/wav", "data": base64.b64encode(open(cache, "rb").read()).decode()}},
        {"text": pedido}]}]}
    for espera in (0, 15, 45):
        time.sleep(espera)
        for modelo in MODELOS_TEXTO:
            req = urllib.request.Request(
                f"https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent",
                data=json.dumps(corpo).encode(),
                headers={"x-goog-api-key": open(voz.CHAVE).read().strip(), "Content-Type": "application/json"})
            try:
                r = json.load(urllib.request.urlopen(req, timeout=120))
                return "".join(p.get("text", "") for p in r["candidates"][0]["content"]["parts"])
            except Exception as e:
                print(f"aviso: transcrição com {modelo} falhou: {str(e)[:100]}")
    return None


def conferir_versos(cache, linhas):
    """Confere frase e ritmo verso a verso: corta a fala nos MESMOS pontos que o vídeo usa para acender
    cada verso na tela, separa os pedaços com silêncio e transcreve um por linha. O pedaço i tem que ser
    o verso i. Devolve None se bate, o motivo se não bate, ou "?" se a API não respondeu."""
    som = voz._ler(cache, SR)
    partes = voz._segmentos(som, SR, linhas)
    pausa = np.zeros(int(1.5 * SR))
    junto = np.concatenate([np.concatenate([p, pausa]) for p in partes])
    tmp = cache.replace(".wav", "_versos.wav")
    motor.salvar_wav(tmp, junto)
    pedido = (f"Este áudio tem {len(partes)} trechos falados em português, separados por silêncios longos. "
              f"Transcreva cada trecho exatamente como foi falado, um trecho por linha, na ordem, "
              f"sem numerar e sem juntar trechos. Responda só com as {len(partes)} linhas.")
    try:
        for _ in range(2):
            fala = transcrever(tmp, pedido)
            if fala is None:
                return "?"
            ditos = [l.strip() for l in fala.splitlines() if l.strip()]
            if len(ditos) == len(linhas):
                break
        else:
            print(f"aviso: a transcrição veio com {len(ditos)} linhas para {len(linhas)} versos; vale a conferência geral")
            nota = parecido(" ".join(ditos), " ".join(linhas))
            return None if nota >= 0.8 else f"a fala não bate com a letra ({nota:.0%})"
        geral = parecido(" ".join(ditos), " ".join(linhas))
        print(f"fala confere {geral:.0%} com a letra")
        if geral < 0.8:
            return f"a fala não bate com a letra ({geral:.0%})"
        for i, (dito, linha) in enumerate(zip(ditos, linhas), 1):
            nota = parecido(dito, linha)
            if nota < 0.6:
                return f"verso {i} fora do ritmo: na tela '{linha[:40]}', falado '{dito[:40]}' ({nota:.0%})"
        return None
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def conferir(cache, linhas):
    """Devolve None se a voz está boa, ou o motivo da reprovação."""
    som = voz._ler(cache, SR)
    dur = len(som) / SR
    if dur < 3:
        return f"áudio curto demais ({dur:.1f} s)"
    letras = sum(len(l) for l in linhas)
    ritmo = letras / dur
    if not 6 <= ritmo <= 30:
        return f"ritmo estranho ({ritmo:.0f} letras/s): fala cortada ou arrastada"
    partes = voz._segmentos(som, SR, linhas)
    if partes is None:
        return "não deu para dividir a fala em versos (faltam pausas)"
    for i, (parte, linha) in enumerate(zip(partes, linhas), 1):
        d = len(parte) / SR
        if d > MAX_VERSO:
            return f"verso {i} longo demais ({d:.1f} s): {linha[:40]}"
        falado = np.sqrt(np.mean(parte ** 2)) if len(parte) else 0
        if d < 0.6 or falado < 0.01:
            return f"verso {i} sem fala ({d:.1f} s): {linha[:40]}"
        esperado = len(linha) / ritmo
        if not 0.4 <= d / esperado <= 2.5:
            return f"verso {i} fora do lugar ({d:.1f} s, esperado ~{esperado:.1f} s): {linha[:40]}"
    return None


def garantir(ep, so_conferir=False):
    """Deixa a voz do episódio pronta e conferida. Devolve None se está boa, ou o motivo da reprovação."""
    linhas = [l.strip() for l in ep["letra"].splitlines() if l.strip()]
    cache = os.path.join(voz.PASTA, f"ep{ep['id']:02d}_gemini.wav")
    marca = cache.replace(".wav", ".conferido")  # só existe depois que frase e ritmo bateram verso a verso
    os.makedirs(voz.PASTA, exist_ok=True)
    motivo = "sem arquivo"
    for tentativa in range(1 if so_conferir else 3):
        if not os.path.exists(cache):
            if so_conferir:
                break
            try:
                dados = voz._tts("\n".join(linhas))
            except Exception as e:  # limite diário (429) ou API fora do ar: fica para a próxima execução
                print(f"ep{ep['id']:02d}: API de voz não gerou agora: {str(e)[:100]}")
                return "LIMITE"
            open(cache, "wb").write(dados)
            time.sleep(8)  # respeita o limite por minuto do plano gratuito
        try:
            motivo = conferir(cache, linhas)
        except Exception:  # arquivo estragado (gravação cortada): apaga e gera de novo
            motivo = "arquivo de voz estragado"
        if motivo is None and voz.disponivel():
            if os.path.exists(marca):
                print(f"ep{ep['id']:02d}: frases e ritmo já conferidos antes")
            else:
                r = conferir_versos(cache, linhas)
                motivo = "frases não conferidas: a transcrição não respondeu (tenta de novo depois)" if r == "?" else r
                if motivo is None:
                    open(marca, "w").write("ok")
        if motivo is None:
            break
        print(f"ep{ep['id']:02d}: tentativa {tentativa + 1} reprovada: {motivo}")
        if motivo.startswith("frases não conferidas"):
            break  # a voz pode estar boa: não gasta outra geração
        if not so_conferir:
            os.remove(cache)
            if os.path.exists(marca):
                os.remove(marca)
    return motivo


def main():
    sys.stdout.reconfigure(line_buffering=True)  # log na ordem certa no GitHub
    ini, fim = int(sys.argv[1]), int(sys.argv[2])
    so_conferir = "--so-conferir" in sys.argv
    cal = json.load(open(motor.CAL, encoding="utf-8"))
    ruins = []
    for ep in cal:
        if not ini <= ep["id"] <= fim or not ep.get("letra") or "compila" in ep["tema"]:
            continue
        try:
            motivo = garantir(ep, so_conferir)
        except Exception:
            import traceback
            traceback.print_exc(file=sys.stdout)
            motivo = "erro inesperado na conferência (ver acima)"
        if motivo == "LIMITE":
            print(f"ep{ep['id']:02d}: limite diário da API de voz; o resto fica para a próxima execução")
            break
        if motivo is None:
            print(f"ep{ep['id']:02d}: voz OK")
        else:
            ruins.append(f"ep{ep['id']:02d}: {motivo}")
    if ruins:
        print("REPROVADOS:\n" + "\n".join(ruins))
        sys.exit(1)
    print("todas as vozes conferidas")


if __name__ == "__main__":
    main()
