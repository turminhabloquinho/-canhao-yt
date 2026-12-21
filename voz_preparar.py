"""Gera e confere a voz dos próximos episódios ANTES do dia de publicar.

Uso:  python voz_preparar.py 45 58          # gera o que falta e confere
      python voz_preparar.py 45 58 --so-conferir
Cada voz aprovada fica em voz/epXX_gemini.wav (o robô diário usa esse arquivo e não chama a API de novo).
Voz reprovada é apagada e pedida de novo (até 3 vezes); se continuar ruim, o script termina com erro
e lista o episódio, para a letra ser ajustada antes do dia dele.
"""
import base64, difflib, json, os, re, sys, time, unicodedata, urllib.request
import numpy as np
import motor, voz

SR = motor.SR
SLOT = motor.LINHA_BEATS * motor.BEAT       # tempo de cada verso na tela
MAX_VERSO = (SLOT - 0.3) * 1.6               # acima disso nem acelerando cabe

MODELOS_TEXTO = ["gemini-3.8-flash", "gemini-2.5-flash"]  # o primeiro que responder transcreve a voz


def _palavras(texto):
    texto = unicodedata.normalize("NFD", texto.lower())
    texto = "".join(c for c in texto if unicodedata.category(c) != "Mn")
    nums = "zero um dois tres quatro cinco seis sete oito nove dez".split()
    return [nums[int(w)] if w.isdigit() and int(w) <= 10 else w for w in re.findall(r"[a-z0-9]+", texto)]


def parecido(fala, letra):
    """0 a 1: quanto a fala transcrita bate com a letra, palavra por palavra."""
    return difflib.SequenceMatcher(None, _palavras(fala), _palavras(letra)).ratio()


def transcrever(cache):
    """Texto do que a voz fala, ou None se nenhum modelo respondeu (aí vale só a conferência do áudio)."""
    corpo = {"contents": [{"parts": [
        {"inlineData": {"mimeType": "audio/wav", "data": base64.b64encode(open(cache, "rb").read()).decode()}},
        {"text": "Transcreva exatamente o que é falado neste áudio, em português. Responda só com o texto falado."}]}]}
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
    os.makedirs(voz.PASTA, exist_ok=True)
    motivo = "sem arquivo"
    for tentativa in range(1 if so_conferir else 3):
        if not os.path.exists(cache):
            if so_conferir:
                break
            open(cache, "wb").write(voz._tts("\n".join(linhas)))
            time.sleep(8)  # respeita o limite por minuto do plano gratuito
        motivo = conferir(cache, linhas)
        if motivo is None and voz.disponivel():
            fala = transcrever(cache)
            if fala is not None:
                nota = parecido(fala, " ".join(linhas))
                print(f"ep{ep['id']:02d}: fala confere {nota:.0%} com a letra")
                if nota < 0.8:
                    motivo = f"a fala não bate com a letra ({nota:.0%}): {fala[:80]}"
        if motivo is None:
            break
        print(f"ep{ep['id']:02d}: tentativa {tentativa + 1} reprovada: {motivo}")
        if not so_conferir:
            os.remove(cache)
    return motivo


def main():
    ini, fim = int(sys.argv[1]), int(sys.argv[2])
    so_conferir = "--so-conferir" in sys.argv
    cal = json.load(open(motor.CAL, encoding="utf-8"))
    ruins = []
    for ep in cal:
        if not ini <= ep["id"] <= fim or not ep.get("letra") or "compila" in ep["tema"]:
            continue
        motivo = garantir(ep, so_conferir)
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
