#!/usr/bin/env python3
"""Painel dos trilhos de SP - servidor local (só biblioteca padrão do Python).
Uso:  py servidor.py   |   py servidor.py --diagnostico"""
import html, json, os, re, sys, threading, time, webbrowser
import urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = 8765
AQUI = os.path.dirname(os.path.abspath(__file__))
UA = {"User-Agent": "Mozilla/5.0 (PainelTrilhosSP)"}
LINHAS = [1, 2, 3, 4, 5, 7, 8, 9, 10, 11, 12, 13, 15, 17]

# ATENÇÃO: endereços CANDIDATOS, ainda não verificados. Ajustar após o diagnóstico.
# Metrô: o status fica num quadro embutido na home ("Direto do Metrô"), nesta página.
FONTES_STATUS = ["https://www.metro.sp.gov.br/wp-content/themes/metrosp/direto-metro.php?embed=1"]
# Só para o diagnóstico (CPTM bloqueia leitura automática; os demais são palpites a verificar):
FONTES_TESTE = ["https://t.me/s/DiretoDosTrens"]  # Direto dos Trens (canal público no Telegram)
CONSULTAS = [
    'metrô OR CPTM OR ViaMobilidade OR ViaQuatro OR "trens de São Paulo" when:2d',
    'transporte público "São Paulo" when:2d',  # só entra se a primeira render pouco
]

STATUS = [("velocidade reduzida", "reduzida"), ("paralisad", "paralisada"),
          ("encerrad", "fechada"), ("fechad", "fechada"), ("normal", "normal")]
PESO = {"metrô": 3, "cptm": 3, "viamobilidade": 3, "viaquatro": 3, "tic trens": 3, "trem": 2,
        "linha": 2, "estação": 2, "greve": 2, "falha": 2, "paralis": 2, "tarifa": 1, "obras": 1}

TG_URL = "https://t.me/s/DiretoDosTrens"  # canal público do Direto dos Trens (serviço não oficial)
HASHTAGS = {"MetroSP": "Metrô", "CPTM": "CPTM", "ViaMobilidade": "ViaMobilidade", "ViaQuatro": "ViaQuatro",
            "TICTrens": "TIC Trens", "TriviaTrens": "Trivia Trens"}
IDADE_MAX_TG = 3.5 * 3600  # o resumo sai a cada ~2 h; mais velho que isso = fonte parada

ESTADO = {"status": {"lines": {}, "updated": None}, "news": {"items": [], "updated": None}}


def agora():
    return datetime.now(timezone.utc).isoformat()


def baixar(url, t=15):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=t) as r:
        return r.read().decode("utf-8", "replace")


def ler_status(pagina):
    """Tentativa genérica: acha 'Linha N' e a primeira palavra de status logo depois.
    Nunca assume 'normal': sem achado, a linha fica 'semdados'."""
    t = re.sub(r"<(script|style).*?</\1>", " ", pagina, flags=re.S | re.I)
    t = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", t)))
    out = {}
    for n in LINHAS:
        for m in re.finditer(rf"Linha\s*0?{n}(?!\d)", t, re.I):
            trecho = t[m.end(): m.end() + 120].lower()
            achados = [(trecho.find(k), v) for k, v in STATUS if k in trecho]
            if achados:
                out[n] = min(achados)[1]
                break
    return out


def classificar(txt):
    t = txt.lower()
    for chave, cod in [("paralis", "paralisada"), ("reduzid", "reduzida"), ("intervalo", "reduzida"), ("parcial", "parcial"),
                       ("transit", "transitoria"), ("encerrad", "fechada"), ("fechad", "fechada"),
                       ("normal", "normal")]:
        if chave in t:
            return cod
    return "outro"


def ler_embed(pagina):
    """Lê o quadro 'Direto do Metrô': um <li class="linha"> por linha, com número, status e mensagem."""
    out = {}
    for li in re.findall(r'<li class="linha[^"]*">(.*?)</li>', pagina, re.S):
        n = re.search(r'linha-numero[^>]*>\s*(\d+)', li)
        sit = re.search(r'class="linha-situacao"[^>]*>\s*([^<]*?)\s*<', li)
        if not (n and sit):
            continue
        txt = html.unescape(sit.group(1)).strip()
        cod = classificar(txt)
        titulo = re.search(r'\stitle="(\[[^"]*)"', li)
        op, msg = "", ""
        if titulo:
            t = html.unescape(titulo.group(1))
            m = re.match(r"\[([^\]]+)\]\s*(.*?)\s*(\(atualizado[^)]*\))?\s*$", t, re.S)
            if m:
                op, msg = m.group(1), m.group(2)
        out[int(n.group(1))] = {"s": cod, "txt": txt, "op": op,
                                "msg": "" if cod == "normal" else msg}
    return out


def _linhas(bloco):
    t = re.sub(r"<br\s*/?>", "\n", bloco)
    return [l.strip() for l in html.unescape(re.sub(r"<[^>]+>", "", t)).split("\n")]


def _reg(txt, desc, hora):
    cod = classificar(txt)
    return {"s": cod, "txt": txt, "msg": "" if cod == "normal" else desc, "t": hora}


def baixar_telegram():
    pagina = baixar(TG_URL)
    for _ in range(3):  # se a página não tiver nenhum resumo, volta mais algumas mensagens
        if "Status Atualizado das Linhas" in pagina:
            break
        ids = [int(i) for i in re.findall(r'data-post="[^/"]+/(\d+)"', pagina)]
        if not ids:
            break
        pagina = baixar(f"{TG_URL}?before={min(ids)}") + pagina
    return pagina


def ler_telegram(pagina):
    """Base = último 'Status Atualizado das Linhas'; avisos de linha posteriores a ele prevalecem."""
    posts = []
    for m in re.finditer(r'data-post="[^/"]+/(\d+)"(.*?)(?=data-post="|\Z)', pagina, re.S):
        txt = re.search(r'<div class="tgme_widget_message_text[^>]*>(.*?)</div>', m.group(2), re.S)
        hora = re.search(r'<time[^>]*datetime="([^"]+)"', m.group(2))
        if txt:
            posts.append((int(m.group(1)), hora.group(1) if hora else None, _linhas(txt.group(1))))
    posts = sorted(set((a, b, tuple(c)) for a, b, c in posts))
    if not posts:
        return {}, {}
    horas = [datetime.fromisoformat(h) for _, h, _ in posts if h]
    if horas and (datetime.now(timezone.utc) - max(horas)).total_seconds() > IDADE_MAX_TG:
        print("[status] Direto dos Trens parado há muito tempo; ignorando.")
        return {}, {}
    estado, ops, base = {}, {}, 0
    resumos = [p for p in posts if p[2] and p[2][0].startswith("Status Atualizado")]
    if resumos:
        base, hora, linhas = resumos[-1]
        for l in linhas[1:]:
            m = re.match(r"Linha\s+(\d+)-[^-]+?\s+-\s+(.*)$", l)
            if m:
                partes = m.group(2).split(" - ", 1)
                estado[int(m.group(1))] = _reg(partes[0], partes[1] if len(partes) > 1 else "", hora)
    for pid, hora, linhas in posts:
        m = re.match(r"Linha\s+(\d+)-", linhas[0]) if linhas else None
        if not m:
            continue
        n = int(m.group(1))
        cheias = [l for l in linhas[1:] if l]
        if not cheias:
            continue
        op = next((l[1:] for l in cheias if l.startswith("#")), "")
        if op:
            ops[n] = HASHTAGS.get(op, op)
        if pid > base:
            desc = " ".join(l for l in cheias[1:] if not l.startswith(("#", "http"))
                            and not re.match(r"\d\d/\d\d/\d{4}", l))
            estado[n] = _reg(cheias[0], desc, hora)
    return estado, ops


def atualizar_status():
    achados, ops = {}, {}
    try:
        tg, ops = ler_telegram(baixar_telegram())
        achados.update(tg)
    except Exception as e:
        print("[status] Direto dos Trens falhou:", e)
    for url in FONTES_STATUS:  # fonte oficial do Metrô, mais confiável, prevalece nas linhas dela
        try:
            achados.update(ler_embed(baixar(url)))
        except Exception as e:
            print("[status] falhou:", url, e)
    for n, v in achados.items():
        if not v.get("op") or v["op"] == v.get("txt"):
            v["op"] = ops.get(n, "")
    if achados or not ESTADO["status"]["lines"]:
        ESTADO["status"] = {"lines": {n: achados.get(n, {"s": "semdados"}) for n in LINHAS},
                            "updated": agora() if achados else None}


def feed(q):
    url = "https://news.google.com/rss/search?" + urllib.parse.urlencode(
        {"q": q, "hl": "pt-BR", "gl": "BR", "ceid": "BR:pt-419"})
    for it in ET.fromstring(baixar(url)).iter("item"):
        tit = html.unescape(it.findtext("title") or "")
        fonte = it.findtext("source") or ""
        if " - " in tit:
            tit, _, f2 = tit.rpartition(" - ")
            fonte = fonte or f2
        try:
            dt = parsedate_to_datetime(it.findtext("pubDate")).astimezone(timezone.utc).isoformat()
        except Exception:
            dt = None
        yield {"title": tit.strip(), "src": fonte, "link": it.findtext("link"), "t": dt}


def pontuar(t):
    t = t.lower()
    return sum(p for k, p in PESO.items() if k in t)


def etiqueta(t):
    t = t.lower()
    if "cptm" in t: return "CPTM"
    if "metrô" in t or "metroviári" in t: return "Metrô"
    if re.search(r"\btrens?\b|viamobilidade|viaquatro|tic trens", t): return "Trens"
    return "SP"


def atualizar_noticias():
    vistos, itens = set(), []
    for i, q in enumerate(CONSULTAS):
        if i and len(itens) >= 10:
            break
        try:
            for x in feed(q):
                k = x["title"].lower()
                if k not in vistos:
                    vistos.add(k)
                    x["tag"] = etiqueta(x["title"])
                    itens.append(x)
        except Exception as e:
            print("[notícias] falhou:", e)
    if itens:
        itens.sort(key=lambda x: (pontuar(x["title"]), x["t"] or ""), reverse=True)
        ESTADO["news"] = {"items": itens[:30], "updated": agora()}


def achar_pagina():
    """Procura index.html; aceita nomes como 'index (1).html' que o navegador cria ao baixar de novo."""
    exato = os.path.join(AQUI, "index.html")
    if os.path.exists(exato):
        return exato
    for f in sorted(os.listdir(AQUI)):
        if f.lower().startswith("index") and f.lower().endswith((".html", ".htm")):
            return os.path.join(AQUI, f)
    return None


class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def do_GET(self):
        p = self.path.split("?")[0]
        if p == "/api/status": return self.enviar(json.dumps(ESTADO["status"]).encode(), "application/json")
        if p == "/api/news": return self.enviar(json.dumps(ESTADO["news"]).encode(), "application/json")
        if p in ("/", "/index.html"):
            arq = achar_pagina()
            if arq:
                with open(arq, "rb") as f:
                    return self.enviar(f.read(), "text/html; charset=utf-8")
            msg = ("<meta charset=utf-8><h2>Arquivo do painel não encontrado</h2>"
                   f"<p>Coloque o arquivo <b>index.html</b> nesta pasta:<br>{html.escape(AQUI)}</p>")
            return self.enviar(msg.encode(), "text/html; charset=utf-8")
        self.send_error(404)

    def enviar(self, corpo, tipo):
        self.send_response(200)
        self.send_header("Content-Type", tipo)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(corpo)


def ciclo(fn, seg):
    while True:
        try: fn()
        except Exception as e: print("[erro]", fn.__name__, e)
        time.sleep(seg)


def diagnostico():
    os.makedirs(os.path.join(AQUI, "diagnostico"), exist_ok=True)
    for i, url in enumerate(FONTES_STATUS + FONTES_TESTE):
        try:
            h = baixar(url)
            with open(os.path.join(AQUI, "diagnostico", f"status{i}.html"), "w", encoding="utf-8") as f:
                f.write(h)
            datas = re.findall(r"(\d\d)/(\d\d)/(\d{4}) (\d\d:\d\d)", h)
            if datas:
                d = max(datas, key=lambda x: (x[2], x[1], x[0], x[3]))
                print("   data mais recente encontrada:", f"{d[0]}/{d[1]}/{d[2]} {d[3]}")
            print(url, "->", len(h), "caracteres; quadro do Metrô:", {k: v["s"] for k, v in ler_embed(h).items()}, "| Telegram:", {k: v["s"] for k, v in ler_telegram(h)[0].items()})
        except Exception as e:
            print(url, "-> FALHOU:", e)
    try:
        n = list(feed(CONSULTAS[0]))
        print("Notícias:", len(n), "itens")
        for x in n[:5]: print("  -", x["title"])
    except Exception as e:
        print("Notícias -> FALHOU:", e)
    print("\nOs arquivos salvos estão na pasta 'diagnostico'.")
    input("Aperte Enter para fechar...")


def abrir_servidor():
    """Usa a primeira porta livre a partir de PORT (evita conflito com outro programa)."""
    for porta in range(PORT, PORT + 30):
        try:
            return ThreadingHTTPServer(("127.0.0.1", porta), H), porta
        except OSError:
            print(f"Porta {porta} ocupada, tentando a próxima...")
    raise SystemExit("Nenhuma porta livre encontrada.")


def autoteste(url):
    time.sleep(1)
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            print(f"[teste] O servidor respondeu ao próprio PC (código {r.status}). Se o navegador falhar, o bloqueio está no navegador ou no antivírus.")
    except Exception as e:
        print("[teste] O servidor NÃO respondeu a si mesmo:", e)


if __name__ == "__main__":
    if "--diagnostico" in sys.argv:
        diagnostico(); sys.exit()
    if not achar_pagina():
        print("AVISO: não achei o index.html em", AQUI)
    srv, porta = abrir_servidor()
    url = f"http://127.0.0.1:{porta}/"
    threading.Thread(target=ciclo, args=(atualizar_status, 90), daemon=True).start()
    threading.Thread(target=ciclo, args=(atualizar_noticias, 480), daemon=True).start()
    threading.Thread(target=autoteste, args=(url,), daemon=True).start()
    print(f"Painel em {url}  (Ctrl+C para encerrar)")
    threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    srv.serve_forever()
