#!/usr/bin/env python3
"""Recebe logs de erro/crash do APK Bless Brasil e posta no Discord.

- Endpoint publico POST /apk/log (sem login), multipart/form-data:
  campos texto nick, versao, aparelho, android, ultima_acao,
  descricao, log (texto de ate 16 KB; maior e cortado em 16 KB) e,
  opcional, o print da tela no campo "arquivo" (aceita tambem
  "print"), png/jpg de ate 5 MB.
  O APK nao carrega token/webhook; quem posta e o bot ja configurado
  aqui (DISCORD_BOT_TOKEN em variavel do host, nunca no codigo).
- Cada envio ganha um protocolo unico BBR-LOG-XXXXXX, guardado em
  arquivo JSON no diretorio de estado (mesmo padrao de apk_provas.py).
  ATENCAO: no Render (plano free, sem disco persistente) esse diretorio
  e efemero e some a cada deploy/restart; o registro duravel do log
  e a mensagem com o protocolo (+ print) no canal de logs/staff.
- A assinatura da imagem e conferida (extensao/content-type nao
  bastam), mencoes sao neutralizadas + allowed_mentions vazio,
  rate limit de 10/hora por IP e tamanho maximo por campo.
- No Discord vai um resumo: cabecalho com os campos + o trecho final
  do log truncado para caber numa mensagem (o crash fica no fim).
"""
import json
import os
import re
import secrets
import string
import threading
import time
import urllib.request
from collections import defaultdict, deque
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
STATE = Path(os.environ.get("PAINEL_STATE_DIR", BASE / "estado"))
REGISTRO_PATH = Path(os.environ.get(
    "APK_LOG_REGISTRO_PATH", STATE / "apk-logs.json"))

CANAL_ID = os.environ.get(
    "DISCORD_APK_LOG_CHANNEL_ID", "1586131476238569523")  # logs/staff
LIMITE_POR_HORA = int(os.environ.get("APK_LOG_LIMITE_HORA", "10"))
MAX_LOG = 16 * 1024  # 16 KB de texto de log
MAX_PRINT = 5 * 1024 * 1024  # 5 MB
MAX_CORPO = MAX_PRINT + MAX_LOG + 512 * 1024  # print + log + multipart
MSG_GRANDE = ("print maior que 5 MB; reduza a imagem e envie de novo")

_CAMPOS = {
    "nick": 80, "versao": 60, "aparelho": 80, "android": 40,
    "ultima_acao": 200, "descricao": 1000,
}
# extensao -> content-types aceitos (octet-stream: alguns Androids
# mandam assim; a assinatura do arquivo e conferida mesmo assim)
_TIPOS = {
    "png": {"image/png", "application/octet-stream"},
    "jpg": {"image/jpeg", "application/octet-stream"},
    "jpeg": {"image/jpeg", "application/octet-stream"},
}
_janela = defaultdict(deque)
_trava = threading.Lock()


def _token():
    bruto = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
    if not bruto:
        return ""
    return bruto if bruto.lower().startswith("bot ") else "Bot " + bruto


def _limpar(texto, limite):
    texto = str(texto or "")[:limite]
    texto = texto.replace("@everyone", "@\u200beveryone")
    texto = texto.replace("@here", "@\u200bhere")
    texto = re.sub(r"<@[!&]?\d+>", "@mencao", texto)
    texto = re.sub(r"<#\d+>", "#canal", texto)
    texto = texto.replace("```", "`\u200b``")
    return texto.strip()


def _rate_limit(ip):
    agora = time.time()
    with _trava:
        fila = _janela[ip]
        while fila and fila[0] < agora - 3600:
            fila.popleft()
        if len(fila) >= LIMITE_POR_HORA:
            return False
        fila.append(agora)
        return True


# ---------------- multipart (so biblioteca padrao) ----------------
def _boundary(content_type):
    for parte in str(content_type or "").split(";"):
        parte = parte.strip()
        if parte.lower().startswith("boundary="):
            valor = parte[len("boundary="):].strip().strip('"')
            return valor.encode() if valor else None
    return None


def _parse_multipart(corpo, content_type):
    """Retorna (campos_texto, arquivo) ou None se nao for multipart.

    arquivo = {"nome", "tipo", "dados"} do campo "arquivo"/"print"
    (ou None). Campo de arquivo vazio (sem nome) conta como sem print.
    """
    if not str(content_type or "").lower().startswith(
            "multipart/form-data"):
        return None
    fronteira = _boundary(content_type)
    if not fronteira:
        return None
    campos, arquivo = {}, None
    for pedaco in corpo.split(b"--" + fronteira):
        if pedaco.startswith(b"--"):  # fronteira final
            break
        if pedaco.startswith(b"\r\n"):
            pedaco = pedaco[2:]
        if pedaco.endswith(b"\r\n"):
            pedaco = pedaco[:-2]
        cabecalho, sep, dados = pedaco.partition(b"\r\n\r\n")
        if not sep:
            continue
        cabecalho = cabecalho.decode("utf-8", "replace")
        nome = re.search(r'name="([^"]+)"', cabecalho)
        if not nome:
            continue
        nome = nome.group(1)
        nome_arquivo = re.search(r'filename="([^"]*)"', cabecalho)
        if nome in ("arquivo", "print") and nome_arquivo is not None:
            if nome_arquivo.group(1) and dados:
                tipo = re.search(r"(?im)^content-type:\s*([^\r\n;]+)",
                                 cabecalho)
                arquivo = {
                    "nome": nome_arquivo.group(1),
                    "tipo": (tipo.group(1).strip().lower()
                             if tipo else ""),
                    "dados": dados,
                }
        elif nome in _CAMPOS or nome == "log":
            if nome_arquivo is None:
                campos[nome] = dados
    return campos, arquivo


def _assinatura_ok(extensao, dados):
    if extensao == "png":
        return dados[:8] == b"\x89PNG\r\n\x1a\n"
    if extensao in ("jpg", "jpeg"):
        return dados[:3] == b"\xff\xd8\xff" and dados[-2:] == b"\xff\xd9"
    return False


# ---------------- protocolo persistente ----------------
def _ler_registro():
    try:
        dados = json.loads(REGISTRO_PATH.read_text(encoding="utf-8"))
        return dados if isinstance(dados, dict) else {}
    except Exception:
        return {}


def _salvar_registro(registro):
    try:
        REGISTRO_PATH.parent.mkdir(parents=True, exist_ok=True)
        # Mantem os 2000 logs mais recentes (o Discord guarda tudo).
        if len(registro) > 2000:
            recentes = sorted(registro.items(),
                              key=lambda kv: kv[1].get("criado_em", 0))
            registro = dict(recentes[-2000:])
        tmp = REGISTRO_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(registro, ensure_ascii=False),
                       encoding="utf-8")
        tmp.replace(REGISTRO_PATH)
    except Exception as exc:
        # Disco efemero no Render: nao perder o log por isso, o
        # registro duravel e a mensagem no Discord.
        print(f"[apk-log] registro nao salvou {type(exc).__name__}",
              flush=True)


def _novo_protocolo(registro):
    alfabeto = string.ascii_uppercase + string.digits
    for _ in range(50):
        codigo = "".join(secrets.choice(alfabeto) for _ in range(6))
        protocolo = f"BBR-LOG-{codigo}"
        if protocolo not in registro:
            return protocolo
    return None


# ---------------- Discord ----------------
def _postar_texto(texto):
    req = urllib.request.Request(
        f"https://discord.com/api/v10/channels/{CANAL_ID}/messages",
        data=json.dumps(
            {"content": texto[:1990],
             "allowed_mentions": {"parse": []}},
            ensure_ascii=False).encode(),
        method="POST")
    req.add_header("Authorization", _token())
    req.add_header("Content-Type", "application/json")
    req.add_header("User-Agent", "BlessBrasilAPKLog/1.0")
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read() or b"{}")


def _postar_com_anexo(texto, nome_anexo, tipo, dados):
    fronteira = "----BlessLog" + secrets.token_hex(16)
    payload = json.dumps(
        {"content": texto[:1990],
         "allowed_mentions": {"parse": []},
         "attachments": [{"id": 0, "filename": nome_anexo}]},
        ensure_ascii=False).encode()
    corpo = b"".join([
        f"--{fronteira}\r\n".encode(),
        b'Content-Disposition: form-data; name="payload_json"\r\n',
        b"Content-Type: application/json\r\n\r\n",
        payload, b"\r\n",
        f"--{fronteira}\r\n".encode(),
        (f'Content-Disposition: form-data; name="files[0]"; '
         f'filename="{nome_anexo}"\r\n').encode(),
        f"Content-Type: {tipo}\r\n\r\n".encode(),
        dados, b"\r\n",
        f"--{fronteira}--\r\n".encode(),
    ])
    req = urllib.request.Request(
        f"https://discord.com/api/v10/channels/{CANAL_ID}/messages",
        data=corpo, method="POST")
    req.add_header("Authorization", _token())
    req.add_header("Content-Type",
                   f"multipart/form-data; boundary={fronteira}")
    req.add_header("User-Agent", "BlessBrasilAPKLog/1.0")
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read() or b"{}")


def _montar_texto(protocolo, campos, log, log_cortado, print_info):
    def campo(chave):
        return campos[chave] or "(nao informado)"

    cabecalho = (
        "🧾 **Log do APK Bless Brasil**\n"
        f"🔖 Protocolo: **{protocolo}**\n"
        f"👤 Nick: {campo('nick')}\n"
        f"📱 Versao: {campo('versao')} | Aparelho: "
        f"{campo('aparelho')} | Android: {campo('android')}\n"
        f"🎮 Ultima acao: {campo('ultima_acao')}\n"
        f"📝 Descricao: {campo('descricao')}"
        + (f"\n🖼️ Print: {print_info}" if print_info else "")
        + ("\n✂️ Log cortado em 16 KB no recebimento."
           if log_cortado else ""))
    if not log:
        return cabecalho[:1990]
    # Resumo: trecho final do log (crash/erro fica no fim), cabendo
    # numa unica mensagem do Discord junto do cabecalho.
    orcamento = 1990 - len(cabecalho) - len("\n```\n\n```")
    if orcamento < 100:
        return cabecalho[:1990]
    resumo = log
    if len(resumo) > orcamento:
        marca = "...(inicio do log cortado)\n"
        resumo = marca + resumo[-(orcamento - len(marca)):]
    return f"{cabecalho}\n```\n{resumo}\n```"


def tratar(corpo, content_type, ip):
    """Retorna (codigo_http, dict_resposta)."""
    if not _rate_limit(str(ip or "?")):
        return 429, {"erro": "muitos logs enviados, tente mais tarde"}
    resultado = _parse_multipart(corpo or b"", content_type)
    if resultado is None:
        return 400, {"erro": "envie como multipart/form-data"}
    bruto, arquivo = resultado
    campos = {k: _limpar(bruto.get(k, b"").decode("utf-8", "replace"),
                         lim)
              for k, lim in _CAMPOS.items()}
    log_bruto = bruto.get("log", b"")
    log_cortado = len(log_bruto) > MAX_LOG
    log = _limpar(log_bruto[:MAX_LOG].decode("utf-8", "replace"),
                  MAX_LOG)
    if not log and not campos["descricao"]:
        return 400, {"erro": "envie o log ou uma descricao do erro"}

    extensao = tipo_anexo = None
    dados_print = b""
    if arquivo:
        dados_print = arquivo["dados"]
        if len(dados_print) > MAX_PRINT:
            return 413, {"erro": MSG_GRANDE}
        nome_original = _limpar(arquivo["nome"], 120)
        extensao = (nome_original.rsplit(".", 1)[-1].lower()
                    if "." in nome_original else "")
        if extensao not in _TIPOS:
            return 415, {"erro": "print nao aceito: envie png ou jpg"}
        if arquivo["tipo"] and arquivo["tipo"] not in _TIPOS[extensao]:
            return 415, {"erro": "print nao aceito: envie png ou jpg"}
        if not _assinatura_ok(extensao, dados_print):
            return 415, {"erro": "arquivo nao parece uma imagem valida"}
        tipo_anexo = {"png": "image/png", "jpg": "image/jpeg",
                      "jpeg": "image/jpeg"}[extensao]
    if not _token():
        return 503, {"erro": "bot nao configurado"}

    with _trava:
        registro = _ler_registro()
        protocolo = _novo_protocolo(registro)
        if not protocolo:
            return 500, {"erro": "falha ao gerar protocolo, tente de novo"}
        registro[protocolo] = {
            "criado_em": int(time.time()),
            "campos": campos,
            "log_bytes": len(log_bruto[:MAX_LOG]),
            "log_cortado": log_cortado,
            "print": (f"{protocolo}.{extensao}" if extensao else None),
            "print_bytes": len(dados_print),
            "discord_mensagem_id": None,
            "anexo_ok": False,
        }
        _salvar_registro(registro)

    print_info = None
    if extensao:
        print_info = (f"{protocolo}.{extensao} "
                      f"({len(dados_print) / 1024:.0f} KB)")
    texto = _montar_texto(protocolo, campos, log, log_cortado,
                          print_info)
    anexo_ok = bool(extensao)
    try:
        if extensao:
            mensagem = _postar_com_anexo(
                texto, f"{protocolo}.{extensao}", tipo_anexo,
                dados_print)
        else:
            mensagem = _postar_texto(texto)
    except Exception as exc:
        print(f"[apk-log] postagem falhou {type(exc).__name__}",
              flush=True)
        if not extensao:
            return 502, {"erro": "falha ao registrar o log"}
        # Print recusado nao perde o log: posta so o texto avisando.
        anexo_ok = False
        aviso = (texto + "\n⚠️ **O print nao foi anexado** (o Discord "
                 "recusou o anexo). Pedir o print de novo citando o "
                 "protocolo.")[:1990]
        try:
            mensagem = _postar_texto(aviso)
        except Exception as exc2:
            print(f"[apk-log] falha ao postar {type(exc2).__name__}",
                  flush=True)
            return 502, {"erro": "falha ao registrar o log"}
    with _trava:
        registro = _ler_registro()
        if protocolo in registro:
            registro[protocolo]["discord_mensagem_id"] = (
                mensagem.get("id") if isinstance(mensagem, dict)
                else None)
            registro[protocolo]["anexo_ok"] = anexo_ok
            _salvar_registro(registro)
    return 200, {"ok": True, "protocolo": protocolo,
                 "anexo": anexo_ok, "log_cortado": log_cortado}
