#!/usr/bin/env python3
"""Central de Avisos da Administracao - Bless Brasil.

Recebe os acontecimentos da cidade gravados pela gamemode em
scriptfiles/AvisosAdmin/fila.ini (modulo avisos_admin.inc) e prepara
as mensagens do canal de logs da administracao no Discord:

- urgente/importante: sai no proximo ciclo, agrupado numa mensagem;
- info (entrou/saiu/logou): segura e vira resumo a cada 5 minutos
  (ou 20 eventos), para nao virar spam;
- repeticao da mesma categoria+texto em 10 minutos so soma contador;
- sem token do bot, as mensagens ficam na fila pendente (estado em
  disco) e saem quando o token existir. Nada se perde nem duplica:
  cada evento tem id unico (boot-seq) gravado no estado.
"""
import json
import os
import re
import threading
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
STATE = Path(os.environ.get("PAINEL_STATE_DIR", BASE / "estado"))
STATE.mkdir(parents=True, exist_ok=True)
ESTADO_PATH = Path(os.environ.get(
    "AVISOS_ADMIN_ESTADO", STATE / "avisos-admin.json"))

INFO, IMPORTANTE, URGENTE = 1, 2, 3
RESUMO_INFO_SEG = int(os.environ.get("AVISOS_ADMIN_RESUMO_SEG", "300"))
RESUMO_INFO_MAX = int(os.environ.get("AVISOS_ADMIN_RESUMO_MAX", "20"))
ANTI_SPAM_SEG = int(os.environ.get("AVISOS_ADMIN_ANTI_SPAM_SEG", "600"))
_LOCK = threading.Lock()

_ICONES = {INFO: "ℹ️", IMPORTANTE: "⚠️", URGENTE: "🚨"}
_NOMES = {INFO: "INFO", IMPORTANTE: "IMPORTANTE", URGENTE: "URGENTE"}


def _estado_padrao():
    return {"vistos": [], "pendentes": [], "infos": [],
            "ultimo_resumo": 0, "ultimos": [], "recentes": {}}


def _carregar():
    try:
        dados = json.loads(ESTADO_PATH.read_text(encoding="utf-8"))
        base = _estado_padrao()
        base.update(dados if isinstance(dados, dict) else {})
        return base
    except Exception:
        return _estado_padrao()


def _salvar(estado):
    estado["vistos"] = estado["vistos"][-1000:]
    estado["ultimos"] = estado["ultimos"][-60:]
    tmp = ESTADO_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(estado, ensure_ascii=False),
                   encoding="utf-8")
    tmp.replace(ESTADO_PATH)


def parse_fila(texto):
    """fila.ini da gamemode -> lista de eventos (dicts)."""
    eventos = []
    for linha in (texto or "").splitlines():
        if "=" not in linha:
            continue
        chave, valor = linha.split("=", 1)
        if not re.fullmatch(r"evento_\d+", chave.strip()):
            continue
        partes = valor.strip().split("|", 4)
        if len(partes) != 5:
            continue
        eid, hora, nivel, categoria, msg = partes
        try:
            eventos.append({
                "id": eid.strip(), "hora": int(hora),
                "nivel": max(INFO, min(URGENTE, int(nivel))),
                "categoria": categoria.strip()[:24] or "CIDADE",
                "texto": msg.strip()[:300],
            })
        except ValueError:
            continue
    return eventos


def _chave_spam(evento):
    texto = re.sub(r"\(x\d+\)\s*$", "", evento["texto"]).strip().lower()
    return f"{evento['categoria']}:{texto}"


def _formatar(evento):
    return (f"{_ICONES[evento['nivel']]} **{_NOMES[evento['nivel']]}** "
            f"[{evento['categoria']}] {evento['texto']}")


def registrar(eventos, agora=None):
    """Registra eventos novos; devolve mensagens prontas p/ Discord.

    As mensagens devolvidas tambem ficam em 'pendentes' ate
    confirmar_envio() ser chamado (sem token, nada se perde).
    """
    agora = int(agora or time.time())
    with _LOCK:
        estado = _carregar()
        vistos = set(estado["vistos"])
        novos = []
        for evento in eventos:
            if evento["id"] in vistos:
                continue
            vistos.add(evento["id"])
            estado["vistos"].append(evento["id"])
            chave = _chave_spam(evento)
            recente = estado["recentes"].get(chave)
            if recente and agora - recente["hora"] <= ANTI_SPAM_SEG \
                    and evento["nivel"] < URGENTE:
                recente["vezes"] = recente.get("vezes", 1) + 1
                recente["hora"] = agora
                continue
            estado["recentes"][chave] = {"hora": agora, "vezes": 1}
            novos.append(evento)
            estado["ultimos"].append(evento)
        # limpa anti-spam velho
        estado["recentes"] = {
            k: v for k, v in estado["recentes"].items()
            if agora - v["hora"] <= ANTI_SPAM_SEG}

        mensagens = []
        urgentes = [e for e in novos if e["nivel"] == URGENTE]
        importantes = [e for e in novos if e["nivel"] == IMPORTANTE]
        infos = [e for e in novos if e["nivel"] == INFO]
        if urgentes:
            mensagens.append(
                "🚨 **AVISOS URGENTES DA CIDADE**\n"
                + "\n".join(_formatar(e) for e in urgentes[:10]))
        if importantes:
            mensagens.append(
                "⚠️ **AVISOS DA CIDADE — ADMINISTRAÇÃO**\n"
                + "\n".join(_formatar(e) for e in importantes[:10]))
        estado["infos"].extend(infos)
        if estado["infos"] and (
                len(estado["infos"]) >= RESUMO_INFO_MAX
                or agora - estado["ultimo_resumo"] >= RESUMO_INFO_SEG):
            resumo = estado["infos"][-RESUMO_INFO_MAX:]
            por_cat = {}
            for e in estado["infos"]:
                por_cat[e["categoria"]] = por_cat.get(e["categoria"], 0) + 1
            contagem = ", ".join(
                f"{cat} {n}" for cat, n in sorted(por_cat.items()))
            mensagens.append(
                f"ℹ️ **RESUMO DA CIDADE** ({len(estado['infos'])} "
                f"acontecimentos: {contagem})\n"
                + "\n".join(_formatar(e) for e in resumo[-8:]))
            estado["infos"] = []
            estado["ultimo_resumo"] = agora
        estado["pendentes"].extend(mensagens)
        _salvar(estado)
        return mensagens


def pendentes():
    with _LOCK:
        return list(_carregar()["pendentes"])


def confirmar_envio(mensagens):
    """Remove da fila pendente o que ja foi postado no Discord."""
    with _LOCK:
        estado = _carregar()
        fila = estado["pendentes"]
        for msg in mensagens:
            if msg in fila:
                fila.remove(msg)
        estado["pendentes"] = fila
        _salvar(estado)


def texto_ultimos(limite=15):
    with _LOCK:
        estado = _carregar()
    ultimos = estado["ultimos"][-limite:][::-1]
    if not ultimos:
        return ("🔔 **CENTRAL DE AVISOS DA ADMINISTRAÇÃO**\n"
                "Nenhum aviso registrado ainda. Entradas, mortes, "
                "punições, tickets e relatórios da cidade aparecem "
                "aqui e no jogo em `/avisosadmin`.")
    linhas = [_formatar(e) for e in ultimos]
    extra = ""
    if estado["pendentes"]:
        extra = (f"\n\n📥 {len(estado['pendentes'])} mensagem(ns) na "
                 "fila aguardando o token do bot no Render.")
    return ("🔔 **ÚLTIMOS AVISOS DA CIDADE**\n" + "\n".join(linhas)
            + extra)


def status():
    with _LOCK:
        estado = _carregar()
    return {"registrados": len(estado["vistos"]),
            "pendentes": len(estado["pendentes"]),
            "infos_agrupadas": len(estado["infos"])}
