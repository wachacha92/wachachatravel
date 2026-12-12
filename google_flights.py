"""
Consulta experimental ao Google Flights (biblioteca fast-flights).
Se der qualquer erro (bloqueio, mudança no site), devolve lista vazia e o bot segue normalmente.
"""
import datetime as dt
import re
import time

import requests

# Google Flights trabalha com aeroportos; a Travelpayouts usa códigos de cidade
AEROPORTO = {
    "SEL": "ICN", "BJS": "PEK", "SHA": "PVG", "TYO": "NRT", "OSA": "KIX",
    "NYC": "JFK", "ORL": "MCO", "STO": "ARN", "YTO": "YYZ", "YMQ": "YUL",
    "SAO": "GRU", "RIO": "GIG", "BUE": "EZE", "LON": "LHR", "PAR": "CDG",
    "MIL": "MXP", "ROM": "FCO", "WAS": "IAD", "CHI": "ORD",
}

_cotacao = {}


def dolar():
    """Cotação USD->BRL (AwesomeAPI). Usada só se o Google devolver preço em dólar."""
    if "USD" not in _cotacao:
        try:
            js = requests.get("https://economia.awesomeapi.com.br/json/last/USD-BRL", timeout=15).json()
            _cotacao["USD"] = float(js["USDBRL"]["bid"])
        except Exception:  # noqa: BLE001
            _cotacao["USD"] = 5.5
    return _cotacao["USD"]


def preco_brl(txt):
    if not txt:
        return None
    s = str(txt)
    num = re.sub(r"[^\d,\.]", "", s)
    if not num:
        return None
    if "R$" in s or "BRL" in s:
        valor = float(num.replace(".", "").replace(",", "."))
        return valor
    valor = float(num.replace(",", ""))
    if "$" in s or "USD" in s:
        return valor * dolar()
    return None


def consultar(origem, destino, ida, volta, log=print):
    """Devolve dict no formato dos bilhetes do bot, ou None. (fast-flights 3.x)"""
    try:
        from fast_flights import FlightQuery, Passengers, create_query, get_flights
    except Exception as e:  # noqa: BLE001
        log(f"  [google] biblioteca indisponível: {e}")
        return None
    o, d = AEROPORTO.get(origem, origem), AEROPORTO.get(destino, destino)
    try:
        q = create_query(
            flights=[FlightQuery(date=ida.isoformat(), from_airport=o, to_airport=d),
                     FlightQuery(date=volta.isoformat(), from_airport=d, to_airport=o)],
            trip="round-trip", seat="economy", passengers=Passengers(adults=1),
            currency="BRL", language="pt-BR",
        )
        res = get_flights(q)
    except Exception as e:  # noqa: BLE001
        log(f"  [google] {origem}->{destino} falhou: {type(e).__name__}: {str(e)[:150]}")
        return None
    opcoes = [f for f in (res or []) if getattr(f, "price", 0) and f.price > 100]
    if not opcoes:
        log(f"  [google] {origem}->{destino}: sem preço na resposta")
        return None
    f = min(opcoes, key=lambda x: x.price)
    nomes = {a.code: a.name for a in getattr(getattr(res, "metadata", None), "airlines", []) or []}
    cias = ", ".join(nomes.get(c, c) for c in (f.airlines or []))[:40]
    return {
        "price": int(f.price), "departure_at": ida.isoformat(), "return_at": volta.isoformat(),
        "transfers": max(0, len(f.flights or []) - 1) if f.flights else None,
        "airline": cias, "link": q.url(), "fonte_dado": "google",
    }


def datas_amostra(meses, duracao_dias, rodada):
    """Escolhe UMA combinação de datas por rodada, girando entre os meses ao longo do dia."""
    if not meses:
        return None
    mes = meses[rodada % len(meses)]
    y, m = map(int, mes.split("-"))
    ida = dt.date(y, m, 10)
    while ida.weekday() != 4:  # primeira sexta-feira a partir do dia 10
        ida += dt.timedelta(days=1)
    return ida, ida + dt.timedelta(days=duracao_dias)


def pausa():
    time.sleep(2.5)
