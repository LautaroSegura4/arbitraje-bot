"""
Bot de Telegram para arbitraje USDT/ARS <-> USD oficial.

Comando:
  /brecha  -> muestra la brecha actual y la ruta de arbitraje sugerida:
              1) banco/casa de cambio más barata para comprar USD oficial (ComparaDólar)
              2) exchange más barato para comprar/swapear USDT con USD, sin P2P (CriptoYa)
              3) plataforma P2P (o SatoshiTango) donde más conviene vender USDT en ARS (CriptoYa)

Además, sigue revisando la brecha en segundo plano y avisa automáticamente
por Telegram si supera el umbral configurado (UMBRAL_PORCENTAJE).

Fuentes de datos (ambas públicas, sin necesidad de API key):
  - ComparaDólar: https://api.comparadolar.ar
  - CriptoYa:     https://criptoya.com/api
"""

import requests
import time
import os
from datetime import datetime

# ====== CONFIGURACIÓN ======
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN")
TELEGRAM_CHAT_IDS = ["6297682528", "13652448844"]
UMBRAL_PORCENTAJE = 5.0          # % de diferencia para el aviso automático
INTERVALO_SEGUNDOS = 60          # cada cuánto revisa la brecha en segundo plano
COOLDOWN_MINUTOS = 30            # no repetir el aviso automático antes de este tiempo

TELEGRAM_API = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}"
COMPARADOLAR_USD_URL = "https://api.comparadolar.ar/usd"         # bancos/casas de cambio (USD oficial)
CRIPTOYA_USDT_ARS_URL = "https://criptoya.com/api/USDT/ARS/100"  # USDT en ARS (para vender)
CRIPTOYA_USDT_USD_URL = "https://criptoya.com/api/USDT/USD/100"  # USDT con USD (para excluir P2P)

# ComparaDólar no manda el "tipo" (Oficial/MEP/CCL/Cripto) en la API: lo calcula
# su propio sitio en el navegador a partir de esta lista de proveedores conocidos.
# La replicamos acá para poder filtrar "Oficial" nosotros mismos.
PROVEEDORES_CCL = {"astropay", "global66", "wallbit", "wallbit-pro", "plus-crypto"}
PROVEEDORES_MEP = {"fiwind-mep", "cocos", "plus-inversiones"}
PROVEEDORES_CRIPTO = {"fiwind-cripto", "ripio", "nexo", "takenos"}
PROVEEDORES_EXCLUIDOS = {"brubank", "bbva"}

# Plataformas no-P2P conocidas/confiables para comprar USDT con USD (evita
# resultados de baja liquidez que a veces trae CriptoYa, tipo "x4t").
PLATAFORMAS_USD_CONFIABLES = {"nexo", "fiwind", "decrypto", "belo", "satoshitango", "tiendacrypto"}


def es_oficial(item):
    slug = (item.get("slug") or "").lower()
    name = (item.get("name") or "").lower()
    ids = {slug, name}
    if ids & PROVEEDORES_EXCLUIDOS:
        return False
    if ids & PROVEEDORES_CCL:
        return False
    if ids & PROVEEDORES_MEP:
        return False
    if ids & PROVEEDORES_CRIPTO:
        return False
    return True  # todo lo que no esté en esas listas se considera "Oficial" (igual que el sitio)


def obtener_banco_mas_barato():
    """Banco/casa de cambio más barata para COMPRAR USD oficial (ComparaDólar, tipo 'Oficial')."""
    r = requests.get(COMPARADOLAR_USD_URL, timeout=10)
    r.raise_for_status()
    data = r.json()  # lista de proveedores

    mejor_precio = None
    mejor_banco = None
    for item in data:
        if not isinstance(item, dict) or not es_oficial(item):
            continue
        ask = item.get("ask")
        if ask and (mejor_precio is None or ask < mejor_precio):
            mejor_precio = ask
            mejor_banco = item.get("prettyName") or item.get("name")

    return mejor_precio, mejor_banco


def obtener_mejor_venta_usdt():
    """Mejor precio de VENTA de USDT en ARS entre plataformas P2P (pagan directo en
    pesos a tu cuenta), vía CriptoYa. Un exchange normal puede mostrar un precio más
    alto, pero no sirve si no podés retirar en ARS a tu banco."""
    r = requests.get(CRIPTOYA_USDT_ARS_URL, timeout=10)
    r.raise_for_status()
    data = r.json()  # objeto {exchange: {...}}

    mejor_precio = 0
    mejor_exchange = None
    for exchange, valores in data.items():
        if not isinstance(valores, dict) or "p2p" not in exchange.lower():
            continue
        bid = valores.get("bid", 0)
        if bid and bid > mejor_precio:
            mejor_precio = bid
            mejor_exchange = exchange

    return mejor_precio, mejor_exchange


def obtener_mejor_compra_usdt_con_usd():
    """Plataforma más barata para COMPRAR USDT con USD (CriptoYa), sin P2P.
    Restringido a una lista de plataformas conocidas y confiables para evitar
    resultados de baja liquidez/poco confiables que a veces aparecen en CriptoYa."""
    r = requests.get(CRIPTOYA_USDT_USD_URL, timeout=10)
    r.raise_for_status()
    data = r.json()

    mejor_precio = None
    mejor_exchange = None
    for exchange, valores in data.items():
        nombre = exchange.lower()
        if nombre not in PLATAFORMAS_USD_CONFIABLES or not isinstance(valores, dict):
            continue
        ask = valores.get("ask", 0)
        if ask and (mejor_precio is None or ask < mejor_precio):
            mejor_precio = ask
            mejor_exchange = exchange

    return mejor_precio, mejor_exchange


def calcular_brecha():
    """Junta los 3 datos y arma el mensaje de brecha + ruta. Devuelve (pct, mensaje)."""
    precio_oficial, banco = obtener_banco_mas_barato()
    precio_venta_usdt, exchange_venta = obtener_mejor_venta_usdt()
    precio_compra_usdt, exchange_compra = obtener_mejor_compra_usdt_con_usd()

    if not precio_oficial:
        return None, "No se pudo obtener el precio del banco más barato (ComparaDólar /usd)."
    if not precio_venta_usdt:
        return None, "No se pudo obtener el mejor precio de venta de USDT (CriptoYa)."

    diferencia_pct = (precio_venta_usdt - precio_oficial) / precio_oficial * 100

    pasos = [f"1. Comprar USD en {banco} (${precio_oficial:,.2f})"]
    if precio_compra_usdt and exchange_compra:
        pasos.append(f"2. Comprar/swapear USDT con USD en {exchange_compra} (${precio_compra_usdt:,.2f})")
    else:
        pasos.append("2. No se encontró cotización de USDT/USD sin P2P en este momento")
    pasos.append(f"3. Vender USDT en {exchange_venta} (${precio_venta_usdt:,.2f} ARS)")

    mensaje = (
        f"📊 <b>Brecha actual: {diferencia_pct:.2f}%</b>\n\n"
        f"<b>Ruta sugerida:</b>\n" + "\n".join(pasos)
    )
    return diferencia_pct, mensaje


def enviar_telegram(mensaje):
    for chat_id in TELEGRAM_CHAT_IDS:
        try:
            r = requests.post(
                f"{TELEGRAM_API}/sendMessage",
                data={"chat_id": chat_id, "text": mensaje, "parse_mode": "HTML"},
                timeout=10,
            )
            r.raise_for_status()
        except Exception as e:
            print(f"Error enviando Telegram a {chat_id}: {e}")


def revisar_comandos(offset):
    """Revisa mensajes nuevos y responde /brecha o /start. Devuelve el nuevo offset."""
    try:
        r = requests.get(
            f"{TELEGRAM_API}/getUpdates",
            params={"offset": offset, "timeout": 5},
            timeout=10,
        )
        r.raise_for_status()
        data = r.json()
    except Exception as e:
        print(f"Error consultando Telegram: {e}")
        return offset

    for update in data.get("result", []):
        offset = update["update_id"] + 1
        mensaje = update.get("message", {})
        texto = mensaje.get("text", "")
        chat_id = str(mensaje.get("chat", {}).get("id", ""))

        if chat_id not in TELEGRAM_CHAT_IDS:
            continue  # ignora mensajes de otros chats

        comando = texto.strip().lower()
        if comando.startswith("/brecha"):
            print("-> Comando /brecha recibido, calculando...")
            _, mensaje_respuesta = calcular_brecha()
            enviar_telegram(mensaje_respuesta)
        elif comando.startswith("/start"):
            enviar_telegram(
                "Hola! Mandame /brecha en cualquier momento y te digo la "
                "brecha actual y la ruta de arbitraje sugerida."
            )

    return offset


def main():
    print("Bot de arbitraje iniciado. Esperando comandos y revisando la brecha...")
    ultimo_aviso_automatico = None
    ultimo_chequeo_automatico = 0.0
    offset = 0

    while True:
        offset = revisar_comandos(offset)

        if time.time() - ultimo_chequeo_automatico >= INTERVALO_SEGUNDOS:
            ultimo_chequeo_automatico = time.time()
            try:
                diferencia_pct, mensaje = calcular_brecha()
                ahora = datetime.now().strftime("%H:%M:%S")
                if diferencia_pct is not None:
                    print(f"[{ahora}] Diferencia: {diferencia_pct:.2f}%")
                    if diferencia_pct > UMBRAL_PORCENTAJE:
                        puede_avisar = (
                            ultimo_aviso_automatico is None
                            or (datetime.now() - ultimo_aviso_automatico).total_seconds() > COOLDOWN_MINUTOS * 60
                        )
                        if puede_avisar:
                            enviar_telegram("🚨 <b>Alerta automática</b>\n\n" + mensaje)
                            ultimo_aviso_automatico = datetime.now()
                            print("-> Aviso automático enviado")
                else:
                    print(f"[{ahora}] {mensaje}")
            except Exception as e:
                print(f"Error en la revisión automática: {e}")

        time.sleep(2)


if __name__ == "__main__":
    main()
