#!/usr/bin/env python3
"""Central de comandos do painel: catalogo, risco e status sem segredos."""
import json
import re
import unicodedata
from collections import Counter
from pathlib import Path

BASE = Path(__file__).resolve().parent
CATALOGO = BASE / "comandos_catalogo.json"
ALTO = re.compile(
    r"ban|kick|expuls|prender|cadeia|setadmin|set_admin|reiniciar|"
    r"excluir|apagar|reset|dar.?dinheiro|dar.?coins|diamantes|"
    r"dissolver|desativar|senha", re.I)
MEDIO = re.compile(
    r"teleport|congelar|mutar|org|lider|promover|rebaixar|"
    r"respawn|anuncio|kick", re.I)

ATALHOS_IA = [
    {"nome": "Lari", "comando": "/lari",
     "descricao": "Organizações em geral: líderes, sedes, vagas e regras."},
    {"nome": "Patroa", "comando": "/patroa",
     "descricao": "Bugs, texturas, carros espalhados e objetos fora do lugar."},
    {"nome": "Muse", "comando": "/muse",
     "descricao": "Entrada, quedas e manutenção da cidade."},
]

ACOES_SEGURAS = [
    {"acao": "respawn_veiculos", "rotulo": "🚗 Recolher veículos vazios",
     "risco": "baixo", "permissao": "cidade.acoes",
     "descricao": "Respawn dos veículos sem motorista."},
    {"acao": "anuncio", "rotulo": "📣 Anunciar na cidade",
     "risco": "medio", "permissao": "cidade.acoes",
     "descricao": "Mensagem para todos online; pede o texto antes.",
     "pede_texto": True},
    {"acao": "reiniciar_servidor", "rotulo": "🔄 Reiniciar cidade",
     "risco": "alto", "permissao": "sistema.reiniciar",
     "descricao": "Só fundador, com prévia e Aprovar/Não aprovar.",
     "so_fundador": True},
]


def _norm(texto):
    texto = unicodedata.normalize("NFKD", str(texto or ""))
    return "".join(c for c in texto if not unicodedata.combining(c)).lower()


def risco_de(cmd):
    alvo = " ".join(str(cmd.get(k, "")) for k in
                    ("nome", "uso", "descricao", "categoria"))
    if ALTO.search(alvo) or int(cmd.get("admin_min") or 0) >= 6:
        return "alto"
    if MEDIO.search(alvo) or int(cmd.get("admin_min") or 0) >= 3:
        return "medio"
    return "baixo"


def permissao_de(cmd):
    nivel = int(cmd.get("admin_min") or 0)
    quem = str(cmd.get("quem") or "").strip()
    if nivel:
        return f"Admin {nivel}+ no jogo" + (f" · {quem}" if quem else "")
    return quem or "Jogador"


def carregar():
    dados = json.loads(CATALOGO.read_text(encoding="utf-8"))
    comandos = []
    for bruto in dados.get("comandos", []):
        cmd = {k: bruto.get(k, "") for k in
               ("nome", "uso", "categoria", "quem", "escopo", "descricao")}
        cmd["admin_min"] = int(bruto.get("admin_min") or 0)
        cmd["risco"] = risco_de(bruto)
        cmd["permissao"] = permissao_de(bruto)
        cmd["copiar"] = cmd["uso"] or cmd["nome"]
        comandos.append(cmd)
    comandos.sort(key=lambda c: (_norm(c["categoria"]), _norm(c["nome"])))
    return comandos


def filtrar(comandos, busca="", categoria="", risco=""):
    busca_n = _norm(busca).strip()
    saida = []
    for cmd in comandos:
        if categoria and cmd["categoria"] != categoria:
            continue
        if risco and cmd["risco"] != risco:
            continue
        if busca_n and busca_n not in _norm(" ".join(
                str(cmd.get(k, "")) for k in
                ("nome", "uso", "categoria", "descricao", "permissao"))):
            continue
        saida.append(cmd)
    return saida


def categorias(comandos):
    contagem = Counter(c["categoria"] for c in comandos)
    return [{"nome": nome, "total": total}
            for nome, total in sorted(contagem.items(),
                                      key=lambda x: _norm(x[0]))]


def aprovacao_publica(assunto):
    campos = ("codigo", "tipo", "titulo", "descricao", "contexto",
              "impacto_aprovar", "impacto_reprovar", "ideia_melhoria",
              "status", "criado_em", "expira_em", "cargos_nomes")
    return {k: assunto.get(k, "") for k in campos}
