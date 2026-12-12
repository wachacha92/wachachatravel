#!/usr/bin/env python3
"""
Bot de passagens em promoção (POA/GRU) — roda no GitHub Actions.

- Consulta preços na API de dados da Travelpayouts (Aviasales)
- Guarda histórico em data/historico.csv e calcula a média de cada rota
- Envia alertas pelo Telegram quando o preço fica X% abaixo da média
- Gera o painel em docs/ (GitHub Pages)

Variáveis de ambiente (Secrets do GitHub):
  TRAVELPAYOUTS_TOKEN, TELEGRAM_TOKEN, TELEGRAM_CHAT_ID
Opcional:
  TESTE_TELEGRAM=1  -> só manda uma mensagem de teste e sai
"""
import csv
import datetime as dt
import html
import json
import os
import statistics
import sys
import time
import urllib.parse

import requests
import yaml

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")
DOCS = os.path.join(ROOT, "docs")
HIST = os.path.join(DATA, "historico.csv")
ALERTAS = os.path.join(DATA, "alertas.json")
CIDADES = os.path.join(DATA, "cidades.json")
API = "https://api.travelpayouts.com"

TP_TOKEN = os.environ.get("TRAVELPAYOUTS_TOKEN", "")
TG_TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
TG_CHAT = os.environ.get("TELEGRAM_CHAT_ID", "")

HIST_CAMPOS = ["data", "hora", "origem", "destino", "grupo", "mes", "preco",
               "ida", "volta", "dias", "cia", "escalas", "link"]

agora = dt.datetime.now(dt.timezone(dt.timedelta(hours=-3)))  # horário de Brasília
hoje = agora.date()
stats = {"chamadas": 0, "erros": 0, "bilhetes": 0}


# ----------------------------------------------------------------- utilidades
def carregar_config():
    with open(os.path.join(ROOT, "config.yaml"), encoding="utf-8") as f:
        return yaml.safe_load(f)


def para_data(s):
    if isinstance(s, dt.date):
        return s
    return dt.date.fromisoformat(str(s)[:10])


def brl(v):
    return "R$ " + f"{v:,.0f}".replace(",", ".")


def meses_a_frente(n):
    y, m = hoje.year, hoje.month
    out = []
    for _ in range(n + 1):
        out.append(f"{y:04d}-{m:02d}")
        m += 1
        if m > 12:
            y, m = y + 1, 1
    return out


def bloqueado(ida, volta, cfg):
    for a, b in cfg.get("periodos_bloqueados", []):
        a, b = para_data(a), para_data(b)
        if ida <= b and volta >= a:
            return True
    return False


def mes_bloqueado_inteiro(mes, cfg):
    y, m = map(int, mes.split("-"))
    ini = dt.date(y, m, 1)
    fim = (dt.date(y + (m == 12), m % 12 + 1, 1) - dt.timedelta(days=1))
    for a, b in cfg.get("periodos_bloqueados", []):
        if para_data(a) <= ini and para_data(b) >= fim:
            return True
    return False


def api_get(path, params, auth=True, tentativas=3):
    p = dict(params)
    headers = {"Accept-Encoding": "gzip"}
    if auth:
        headers["X-Access-Token"] = TP_TOKEN
        p["token"] = TP_TOKEN
    for i in range(tentativas):
        try:
            stats["chamadas"] += 1
            r = requests.get(API + path, params=p, headers=headers, timeout=30)
            if r.status_code == 429:
                time.sleep(5 * (i + 1))
                continue
            r.raise_for_status()
            return r.json()
        except Exception as e:  # noqa: BLE001
            if i == tentativas - 1:
                stats["erros"] += 1
                print(f"  ! erro {path} {params.get('origin')}->{params.get('destination')}: {e}")
            time.sleep(2 * (i + 1))
    return None


def link_aviasales(t):
    l = t.get("link") or ""
    return ("https://www.aviasales.com" + l) if l.startswith("/") else l


def link_google(origem, destino, ida, volta):
    q = f"Flights from {origem} to {destino} on {ida.isoformat()} through {volta.isoformat()}"
    return "https://www.google.com/travel/flights?hl=pt-BR&curr=BRL&q=" + urllib.parse.quote(q)


def link_busca_aviasales(origem, destino, ida, volta):
    return f"https://www.aviasales.com/search/{origem}{ida:%d%m}{destino}{volta:%d%m}1"


# ----------------------------------------------------------------- busca
def buscar_ano(origem, destino):
    """Preços de ida e volta encontrados no último ano de buscas, para o ano todo (1 chamada)."""
    js = api_get("/v2/prices/latest", {
        "origin": origem, "destination": destino, "currency": "brl",
        "period_type": "year", "one_way": "false", "limit": 1000, "page": 1,
        "sorting": "price", "show_to_affiliates": "false", "market": "br",
    })
    out = []
    for t in (js or {}).get("data") or []:
        out.append({"price": t.get("value"), "departure_at": t.get("depart_date"),
                    "return_at": t.get("return_date"), "transfers": t.get("number_of_changes"),
                    "airline": "", "link": ""})
    return out


def buscar_mes(origem, destino, mes):
    """Bilhetes de ida e volta saindo no mês informado (mais detalhado; usado na época preferida)."""
    js = api_get("/aviasales/v3/prices_for_dates", {
        "origin": origem, "destination": destino, "departure_at": mes,
        "one_way": "false", "sorting": "price", "currency": "brl",
        "market": "br", "limit": 1000, "unique": "false", "direct": "false",
    })
    if not js or not js.get("success", True):
        return []
    return js.get("data") or []


def filtrar(bilhetes, faixa, cfg):
    dmin, dmax = faixa
    limite = hoje + dt.timedelta(days=cfg.get("antecedencia_minima_dias", 21))
    ok = []
    for t in bilhetes:
        if not t.get("return_at") or not t.get("departure_at") or not t.get("price"):
            continue
        ida, volta = para_data(t["departure_at"]), para_data(t["return_at"])
        dias = (volta - ida).days
        if not (dmin <= dias <= dmax) or ida < limite or bloqueado(ida, volta, cfg):
            continue
        ok.append((float(t["price"]), ida, volta, dias, t))
    ok.sort(key=lambda x: x[0])
    return ok


# ----------------------------------------------------------------- histórico
def ler_historico():
    if not os.path.exists(HIST):
        return []
    with open(HIST, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def gravar_historico(novas):
    existe = os.path.exists(HIST)
    with open(HIST, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=HIST_CAMPOS)
        if not existe:
            w.writeheader()
        w.writerows(novas)


def media_rota(hist, origem, destino, mes, cfg):
    """Mediana dos mínimos diários: primeiro do mesmo mês de viagem, senão da rota toda."""
    janela = hoje - dt.timedelta(days=cfg.get("media_janela_dias", 60))
    min_dias = cfg.get("media_min_dias", 5)

    def mediana(filtro):
        por_dia = {}
        for r in hist:
            if r["origem"] != origem or r["destino"] != destino or not filtro(r):
                continue
            d = para_data(r["data"])
            if d < janela or d >= hoje:
                continue
            p = float(r["preco"])
            por_dia[d] = min(p, por_dia.get(d, p))
        if len(por_dia) >= min_dias:
            return statistics.median(por_dia.values()), len(por_dia)
        return None, len(por_dia)

    m, n = mediana(lambda r: r["mes"] == mes)
    if m:
        return m, f"histórico do mês ({n} dias)"
    m, n = mediana(lambda r: True)
    if m:
        return m, f"histórico da rota ({n} dias)"
    return None, None


# ----------------------------------------------------------------- alertas
def carregar_alertas():
    if os.path.exists(ALERTAS):
        with open(ALERTAS, encoding="utf-8") as f:
            return json.load(f)
    return {}


def deve_alertar(estado, chave, preco, cfg):
    ant = estado.get(chave)
    if not ant:
        return True
    if preco <= ant["preco"] * (1 - cfg.get("realerta_queda", 0.05)):
        return True
    return (hoje - para_data(ant["data"])).days >= cfg.get("realerta_dias", 7)


def telegram(texto):
    if not (TG_TOKEN and TG_CHAT):
        print("[telegram desativado]\n" + texto)
        return
    for i in range(0, len(texto), 3900):
        parte = texto[i:i + 3900]
        try:
            r = requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage", json={
                "chat_id": TG_CHAT, "text": parte, "parse_mode": "HTML",
                "disable_web_page_preview": True}, timeout=30)
            if not r.ok:
                print("  ! telegram:", r.text[:300])
        except Exception as e:  # noqa: BLE001
            print("  ! telegram:", e)


def formatar(a):
    linhas = [f"<b>{html.escape(a['nome'])}</b> — saindo de {a['origem']}",
              f"💰 <b>{brl(a['preco'])}</b> por pessoa (ida e volta)"]
    if a.get("media"):
        linhas.append(f"📉 {a['pct']:.0%} abaixo da média de {brl(a['media'])} ({a['fonte']})")
    else:
        linhas.append(f"📉 {a['fonte']}")
    esc = a["escalas"]
    esc_txt = "direto" if esc == 0 else (f"{esc} escala" + ("s" if esc > 1 else "")) if esc is not None else ""
    extra = " · ".join(x for x in [a.get("cia") or "", esc_txt] if x)
    linhas.append(f"📅 {a['ida']:%d/%m} → {a['volta']:%d/%m/%Y} ({a['dias']} dias)" + (f" · {extra}" if extra else ""))
    if a.get("fora_epoca"):
        linhas.append("⚠️ fora da época preferida")
    links = []
    if a.get("link"):
        links.append(f'<a href="{a["link"]}">Aviasales</a>')
    links.append(f'<a href="{a["google"]}">Google Flights</a>')
    linhas.append("🔗 " + " · ".join(links))
    return "\n".join(linhas)


# ----------------------------------------------------------------- exploração
def carregar_cidades():
    """Mapa código IATA da cidade -> (nome, país). Atualiza a cada 30 dias."""
    if os.path.exists(CIDADES):
        idade = time.time() - os.path.getmtime(CIDADES)
        if idade < 30 * 86400:
            with open(CIDADES, encoding="utf-8") as f:
                return json.load(f)
    js = api_get("/data/pt/cities.json", {}, auth=False)
    if not js:
        if os.path.exists(CIDADES):
            with open(CIDADES, encoding="utf-8") as f:
                return json.load(f)
        return {}
    mapa = {}
    for c in js:
        nome = c.get("name") or (c.get("name_translations") or {}).get("en") or c.get("code")
        mapa[c["code"]] = [nome, c.get("country_code")]
    with open(CIDADES, "w", encoding="utf-8") as f:
        json.dump(mapa, f, ensure_ascii=False)
    return mapa


def explorar(cfg, ja_monitorados):
    exp = cfg.get("exploracao") or {}
    if not exp.get("ativa"):
        return []
    cidades = carregar_cidades()
    teto_pais = {}
    for teto, paises in (exp.get("tetos") or {}).items():
        for p in paises:
            teto_pais[p] = float(teto)
    faixa = cfg["duracao"]["longa"]
    achados = []
    for origem in exp.get("origens", ["POA"]):
        js = api_get("/v2/prices/latest", {
            "origin": origem, "currency": "brl", "period_type": "year",
            "one_way": "false", "limit": 1000, "page": 1, "sorting": "price",
            "show_to_affiliates": "false", "market": "br"})
        for t in (js or {}).get("data") or []:
            dest = t.get("destination")
            if not dest or dest in ja_monitorados:
                continue
            nome, pais = (cidades.get(dest) or [dest, None])
            if pais not in teto_pais:
                continue
            try:
                ida, volta = para_data(t["depart_date"]), para_data(t["return_date"])
            except Exception:  # noqa: BLE001
                continue
            dias = (volta - ida).days
            if not (faixa[0] <= dias <= faixa[1]) or bloqueado(ida, volta, cfg):
                continue
            if ida < hoje + dt.timedelta(days=cfg.get("antecedencia_minima_dias", 21)):
                continue
            teto = teto_pais[pais] + (cfg.get("ajuste_poa", 600) if origem == "POA" else 0)
            preco = float(t.get("value") or 0)
            if 0 < preco <= teto:
                achados.append({
                    "grupo": "exploracao", "titulo_grupo": "🧭 Achados da varredura",
                    "origem": origem, "destino": dest, "nome": f"{nome} ({pais})",
                    "preco": preco, "ida": ida, "volta": volta, "dias": dias,
                    "cia": "", "escalas": t.get("number_of_changes"),
                    "link": link_busca_aviasales(origem, dest, ida, volta),
                    "google": link_google(origem, dest, ida, volta),
                    "media": None, "pct": None,
                    "fonte": f"dentro do teto de {brl(teto)} para destinos incomuns",
                })
    return achados


# ----------------------------------------------------------------- principal
def main():
    cfg = carregar_config()
    os.makedirs(DATA, exist_ok=True)
    os.makedirs(DOCS, exist_ok=True)

    if os.environ.get("TESTE_TELEGRAM") == "1":
        telegram("✅ <b>Bot de passagens conectado!</b>\nSe você está lendo isto, o Telegram está funcionando.")
        return

    if not TP_TOKEN:
        sys.exit("Falta o secret TRAVELPAYOUTS_TOKEN.")

    hist = ler_historico()
    estado = carregar_alertas()
    meses = meses_a_frente(cfg.get("meses_a_frente", 12))
    novas_linhas, candidatos, painel = [], [], []
    monitorados = set()

    for gid, g in cfg["grupos"].items():
        faixa = cfg["duracao"][g.get("duracao", "longa")]
        for dest, (nome, ref) in g["destinos"].items():
            monitorados.add(dest)
            epoca = (g.get("epoca_por_destino") or {}).get(dest, g.get("epoca") or [])
            for origem in g["origens"]:
                melhor_rota = None
                brutos = buscar_ano(origem, dest)
                time.sleep(0.3)
                for mes in meses:  # busca detalhada só nos meses da época preferida
                    if epoca and int(mes[5:]) in epoca and not mes_bloqueado_inteiro(mes, cfg):
                        brutos += buscar_mes(origem, dest, mes)
                        time.sleep(0.3)
                ok = filtrar(brutos, faixa, cfg)
                stats["bilhetes"] += len(ok)
                melhor_por_mes = {}
                for b in ok:  # já ordenado por preço
                    melhor_por_mes.setdefault(f"{b[1]:%Y-%m}", b)
                for mes, (preco, ida, volta, dias, t) in sorted(melhor_por_mes.items()):
                    item = {
                        "grupo": gid, "titulo_grupo": g.get("titulo", gid),
                        "origem": origem, "destino": dest, "nome": nome, "mes": mes,
                        "preco": preco, "ida": ida, "volta": volta, "dias": dias,
                        "cia": t.get("airline", ""), "escalas": t.get("transfers"),
                        "link": link_aviasales(t) or link_busca_aviasales(origem, dest, ida, volta),
                        "google": link_google(origem, dest, ida, volta),
                    }
                    novas_linhas.append({
                        "data": hoje.isoformat(), "hora": agora.strftime("%H:%M"),
                        "origem": origem, "destino": dest, "grupo": gid, "mes": mes,
                        "preco": f"{preco:.0f}", "ida": ida.isoformat(), "volta": volta.isoformat(),
                        "dias": dias, "cia": item["cia"], "escalas": item["escalas"], "link": item["link"],
                    })

                    # referência: histórico próprio ou preço de referência do config
                    media, fonte = media_rota(hist, origem, dest, mes, cfg)
                    ref_aj = float(ref) + (cfg.get("ajuste_poa", 600)
                                           if origem == "POA" and g.get("ref_origem", "GRU") == "GRU" else 0)
                    if not media:
                        media, fonte = ref_aj, "referência inicial"
                    fora =bool(epoca) and ida.month not in epoca
                    minimo = cfg["desconto_minimo_fora_epoca"] if fora else cfg["desconto_minimo"]
                    pct = (media - preco) / media
                    item.update(media=media, fonte=fonte, pct=pct, fora_epoca=fora)

                    if g.get("usa_teto"):
                        passa = preco <= ref_aj and (fonte == "referência inicial" or pct >= 0.10)
                        if passa and fonte == "referência inicial":
                            item["media"], item["fonte"] = None, f"dentro do teto de {brl(ref_aj)} para destinos incomuns"
                    else:
                        passa = pct >= minimo
                    if passa:
                        candidatos.append(item)
                    if not melhor_rota or preco < melhor_rota["preco"]:
                        melhor_rota = item
                if melhor_rota:
                    painel.append(melhor_rota)
                print(f"{origem}->{dest}: " + (brl(melhor_rota['preco']) if melhor_rota else "sem preço"))

    candidatos += explorar(cfg, monitorados)

    # ---- alertas (um por rota/datas, sem repetir)
    enviar = []
    for a in sorted(candidatos, key=lambda x: (-(x.get("pct") or 0), x["preco"])):
        chave = f"{a['origem']}-{a['destino']}-{a['ida']:%Y-%m}"  # rota + mês de ida
        # só a melhor oferta de cada rota por rodada, no máximo 15 alertas
        if any(e["origem"] == a["origem"] and e["destino"] == a["destino"] for e in enviar) or len(enviar) >= 15:
            continue
        if deve_alertar(estado, chave, a["preco"], cfg):
            a["_chave"] = chave
            enviar.append(a)
            estado[chave] = {"preco": a["preco"], "data": hoje.isoformat()}

    if enviar:
        ordem = list(cfg["grupos"].keys()) + ["exploracao"]
        enviar.sort(key=lambda x: (ordem.index(x["grupo"]), x["preco"]))
        blocos, atual = ["✈️ <b>PROMOÇÃO DE PASSAGENS</b>"], None
        for a in enviar:
            if a["titulo_grupo"] != atual:
                atual = a["titulo_grupo"]
                blocos.append(f"\n<b>━━ {html.escape(atual)} ━━</b>")
            blocos.append(formatar(a) + "\n")
        blocos.append("<i>Preços de buscas recentes — confira no site antes de comprar.</i>")
        telegram("\n".join(blocos))
    elif cfg.get("aviso_semanal") and hoje.weekday() == 0 and agora.hour < 9:
        telegram(f"🤖 Bot de passagens ativo. {len(painel)} rotas monitoradas, sem promoções novas agora.")

    # limpa alertas antigos (90 dias)
    estado = {k: v for k, v in estado.items() if (hoje - para_data(v["data"])).days < 90}
    with open(ALERTAS, "w", encoding="utf-8") as f:
        json.dump(estado, f, ensure_ascii=False, indent=1)

    gravar_historico(novas_linhas)
    gerar_painel(cfg, painel, enviar, ler_historico())
    print(f"\nResumo: {stats['chamadas']} chamadas, {stats['erros']} erros, "
          f"{stats['bilhetes']} bilhetes válidos, {len(candidatos)} candidatos, {len(enviar)} alertas enviados.")


def gerar_painel(cfg, painel, enviados, hist):
    """Grava docs/data.json, lido pelo docs/index.html."""
    corte = hoje - dt.timedelta(days=180)
    series = {}
    for r in hist:
        d = para_data(r["data"])
        if d < corte:
            continue
        k = f"{r['origem']}-{r['destino']}"
        p = float(r["preco"])
        dia = series.setdefault(k, {})
        dia[r["data"]] = min(p, dia.get(r["data"], p))
    rotas = []
    for it in painel:
        k = f"{it['origem']}-{it['destino']}"
        rotas.append({
            "chave": k, "grupo": it["titulo_grupo"], "origem": it["origem"], "destino": it["destino"],
            "nome": it["nome"], "preco": round(it["preco"]), "media": round(it["media"]) if it.get("media") else None,
            "pct": round(it["pct"], 3) if it.get("pct") is not None and it.get("media") else None,
            "fonte": it.get("fonte"),
            "ida": it["ida"].isoformat(), "volta": it["volta"].isoformat(), "dias": it["dias"],
            "cia": it.get("cia"), "escalas": it.get("escalas"), "link": it.get("link"), "google": it["google"],
            "fora_epoca": it.get("fora_epoca", False),
            "serie": sorted(series.get(k, {}).items()),
        })
    out = {
        "atualizado": agora.strftime("%d/%m/%Y %H:%M"),
        "rotas": rotas,
        "alertas": [{"nome": a["nome"], "origem": a["origem"], "preco": round(a["preco"]),
                     "pct": a.get("pct"), "ida": a["ida"].isoformat(), "volta": a["volta"].isoformat(),
                     "google": a["google"], "link": a.get("link")} for a in enviados],
    }
    with open(os.path.join(DOCS, "data.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False)


if __name__ == "__main__":
    main()
