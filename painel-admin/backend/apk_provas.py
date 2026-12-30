#!/usr/bin/env python3
"""Recebe provas de clipe do APK Bless Brasil e posta no Discord.

- Endpoint publico POST /apk/prova (sem login), multipart/form-data:
  campos texto quem_enviou, acusado, vitima, testemunhas, descricao,
  versao e o arquivo de video no campo "arquivo" (mp4/mov/webm).
  O APK nao carrega token/webhook; quem posta e o bot ja configurado
  aqui (DISCORD_BOT_TOKEN em variavel do host, nunca no codigo).
- Video de no maximo 25 MB (limite de anexo do Discord sem Nitro);
  maior que isso e recusado com 413 antes de postar qualquer coisa.
- Cada prova ganha um protocolo unico BBR-PROVA-XXXXXX, guardado em
  arquivo JSON no diretorio de estado (mesmo padrao de autonomia.py).
  ATENCAO: no Render (plano free, sem disco persistente) esse diretorio
  e efemero e some a cada deploy/restart; o registro duravel da prova
  e a mensagem com o protocolo + anexo no canal de logs/staff.
- Mencionoes neutralizadas + allowed_mentions vazio, rate limit por IP
  e tamanho maximo por campo.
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
    "APK_PROVAS_REGISTRO_PATH", STATE / "apk-provas.json"))

CANAL_ID = os.environ.get(
    "DISCORD_APK_PROVAS_CHANNEL_ID", "1586131476238569523")  # logs/staff
LIMITE_POR_HORA = int(os.environ.get("APK_PROVAS_LIMITE_HORA", "5"))
MAX_VIDEO = 25 * 1024 * 1024  # 25 MB: anexo do Discord sem Nitro
MAX_CORPO = MAX_VIDEO + 1024 * 1024  # video + campos/cabecalhos multipart
MSG_GRANDE = ("video maior que 25 MB (limite do Discord); "
              "corte ou comprima o clipe e envie de novo")

_CAMPOS = {
    "quem_enviou": 80, "acusado": 80, "vitima": 80,
    "testemunhas": 200, "descricao": 1000, "versao": 60,
}
# extensao -> content-types aceitos (octet-stream: alguns Androids
# mandam assim; a assinatura do arquivo e conferida mesmo assim)
_TIPOS = {
    "mp4": {"video/mp4", "application/octet-stream"},
    "mov": {"video/quicktime", "video/mp4", "application/octet-stream"},
    "webm": {"video/webm", "application/octet-stream"},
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

    arquivo = {"nome", "tipo", "dados"} do campo "arquivo" (ou None).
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
        if nome == "arquivo" and nome_arquivo is not None:
            tipo = re.search(r"(?im)^content-type:\s*([^\r\n;]+)",
                             cabecalho)
            arquivo = {
                "nome": nome_arquivo.group(1),
                "tipo": (tipo.group(1).strip().lower()
                         if tipo else ""),
                "dados": dados,
            }
        elif nome in _CAMPOS and nome_arquivo is None:
            campos[nome] = dados.decode("utf-8", "replace")
    return campos, arquivo


def _assinatura_ok(extensao, dados):
    if extensao in ("mp4", "mov"):
        return len(dados) > 8 and dados[4:8] == b"ftyp"
    if extensao == "webm":
        return dados[:4] == b"\x1a\x45\xdf\xa3"  # EBML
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
        # Mantem as 2000 provas mais recentes (o Discord guarda tudo).
        if len(registro) > 2000:
            recentes = sorted(registro.items(),
                              key=lambda kv: kv[1].get("criado_em", 0))
            registro = dict(recentes[-2000:])
        tmp = REGISTRO_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(registro, ensure_ascii=False),
                       encoding="utf-8")
        tmp.replace(REGISTRO_PATH)
    except Exception as exc:
        # Disco efemero no Render: nao perder a prova por isso, o
        # registro duravel e a mensagem no Discord.
        print(f"[apk-provas] registro nao salvou {type(exc).__name__}",
              flush=True)


def _novo_protocolo(registro):
    alfabeto = string.ascii_uppercase + string.digits
    for _ in range(50):
        codigo = "".join(secrets.choice(alfabeto) for _ in range(6))
        protocolo = f"BBR-PROVA-{codigo}"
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
    req.add_header("User-Agent", "BlessBrasilAPKProvas/1.0")
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read() or b"{}")


def _postar_com_anexo(texto, nome_anexo, tipo, dados):
    fronteira = "----BlessProva" + secrets.token_hex(16)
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
    req.add_header("User-Agent", "BlessBrasilAPKProvas/1.0")
    with urllib.request.urlopen(req, timeout=120) as resp:
        return json.loads(resp.read() or b"{}")


def tratar(corpo, content_type, ip):
    """Retorna (codigo_http, dict_resposta)."""
    if not _rate_limit(str(ip or "?")):
        return 429, {"erro": "muitas provas enviadas, tente mais tarde"}
    resultado = _parse_multipart(corpo or b"", content_type)
    if resultado is None:
        return 400, {"erro": "envie como multipart/form-data"}
    bruto, arquivo = resultado
    campos = {k: _limpar(bruto.get(k), lim)
              for k, lim in _CAMPOS.items()}
    if not arquivo or not arquivo["dados"]:
        return 400, {"erro": "arquivo de video nao enviado"}
    dados = arquivo["dados"]
    if len(dados) > MAX_VIDEO:
        return 413, {"erro": MSG_GRANDE}
    nome_original = _limpar(arquivo["nome"], 120)
    extensao = (nome_original.rsplit(".", 1)[-1].lower()
                if "." in nome_original else "")
    if extensao not in _TIPOS:
        return 415, {"erro": "formato nao aceito: envie mp4, mov ou webm"}
    if arquivo["tipo"] and arquivo["tipo"] not in _TIPOS[extensao]:
        return 415, {"erro": "formato nao aceito: envie mp4, mov ou webm"}
    if not _assinatura_ok(extensao, dados):
        return 415, {"erro": "arquivo nao parece um video valido"}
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
            "arquivo": nome_original,
            "tamanho": len(dados),
            "discord_mensagem_id": None,
            "anexo_ok": False,
        }
        _salvar_registro(registro)

    def campo(chave):
        return campos[chave] or "(nao informado)"

    # IA juiza: abre processo BBR-PROC ligado ao protocolo (embed no
    # canal de julgamentos). Falha aqui nao perde a prova.
    processo = None
    try:
        import ia_juiza
        processo = ia_juiza.abrir_processo(
            protocolo, campos, arquivo=nome_original)["processo"]
    except Exception as exc:
        print(f"[apk-provas] ia-juiza falhou {type(exc).__name__}",
              flush=True)

    tamanho_mb = len(dados) / (1024 * 1024)
    texto = (
        "🎬 **Prova de clipe — APK Bless Brasil**\n"
        f"🧾 Protocolo: **{protocolo}**\n"
        + (f"⚖️ Processo: **{processo}** (copie este numero)\n"
           if processo else "")
        + f"👤 Quem enviou: {campo('quem_enviou')}\n"
        f"🎯 Acusado: {campo('acusado')}\n"
        f"🩸 Vitima: {campo('vitima')}\n"
        f"👀 Testemunhas: {campo('testemunhas')}\n"
        f"📝 Descricao: {campo('descricao')}\n"
        f"📱 Versao do APK: {campo('versao')}\n"
        f"📎 Arquivo: {nome_original or 'video'} "
        f"({tamanho_mb:.1f} MB)")
    nome_anexo = f"{protocolo}.{extensao}"
    tipo_anexo = {"mp4": "video/mp4", "mov": "video/quicktime",
                  "webm": "video/webm"}[extensao]
    anexo_ok = True
    try:
        mensagem = _postar_com_anexo(texto, nome_anexo, tipo_anexo, dados)
    except Exception as exc:
        print(f"[apk-provas] anexo falhou {type(exc).__name__}",
              flush=True)
        anexo_ok = False
        aviso = (texto + "\n⚠️ **O video nao foi anexado** (o Discord "
                 "recusou o anexo). Pedir o clipe de novo, menor ou "
                 "em outro formato, citando o protocolo.")
        try:
            mensagem = _postar_texto(aviso)
        except Exception as exc2:
            print(f"[apk-provas] falha ao postar {type(exc2).__name__}",
                  flush=True)
            return 502, {"erro": "falha ao registrar a prova"}
    with _trava:
        registro = _ler_registro()
        if protocolo in registro:
            registro[protocolo]["discord_mensagem_id"] = (
                mensagem.get("id") if isinstance(mensagem, dict)
                else None)
            registro[protocolo]["anexo_ok"] = anexo_ok
            _salvar_registro(registro)
    return 200, {"ok": True, "protocolo": protocolo,
                 "processo": processo, "anexo": anexo_ok}
