#!/usr/bin/env python3
"""IA própria do Bless Brasil — sem gastar, sem API paga, sem conta nova.

Um cérebro local (regras + base de conhecimento + aprendizado aprovado)
que atende nas três personas que o Paulo já aprovou:

  👑 Patroa  — atendimento: APK, servidor, conta, organizações, regras,
               suporte/ticket, doações (nunca promete pagamento/punição).
  🧠 Tila    — pesquisa e construção. SOMENTE o Paulo (papel="paulo").
               Nunca publica sozinha: devolve plano + protocolo p/ aprovar.
  💬 Muse    — Pipa na cidade: protocolo de bug/reclamação (/muse, /bug),
               comandos de administração e status. Registra, não finge.

Como funciona (custo zero):
  1. Normaliza o texto em português (sem acento/caixa).
  2. Pontua as intenções da base `conhecimento.json` + o que o Paulo
     ensinou e aprovou (SQLite local). Melhor pontuação responde.
  3. Não soube? Não inventa: gera protocolo BBR-IA-000001, guarda a
     pergunta na fila do Paulo e responde com honestidade.
  4. Paulo ensina a resposta certa (`ensinar`) e ela passa a valer
     para todos — é assim que a IA própria aprende, sem mensalidade.

Segurança:
  - Senha/token/código na mensagem: mascarado, nunca guardado, e a IA
    avisa para não compartilhar.
  - Tila só obedece ao Paulo; jogador/staff recebem recusa educada.
  - Nenhuma ação (publicar, punir, pagar, setar cargo) é executada:
    a IA propõe e pede aprovação, como o Paulo mandou.
  - Só biblioteca padrão do Python. Roda no Render atual, no site
    (via painel), no Discord e alimenta a resposta do /muse no jogo.
"""
import argparse
import json
import os
import re
import sqlite3
import unicodedata
from pathlib import Path

BASE = Path(__file__).resolve().parent
CONHECIMENTO = BASE / "conhecimento.json"
DB_PADRAO = Path(os.environ.get(
    "BLESS_IA_DB",
    Path(os.environ.get("PAINEL_STATE_DIR", BASE.parent / "estado"))
    / "ia-bless.db"))

PERSONAS = {
    "patroa": "👑 Patroa Bless Brasil",
    "tila": "🧠 Tila — IA construtora",
    "muse": "💬 Pipa/Muse",
}

# Palavras que indicam cada persona no modo automático.
ROTA = {
    "tila": ["tila", "construir", "construa", "pesquisar sistema",
             "montar sistema", "criar predio", "criar casa", "skin nova",
             "carro novo", "mapa novo", "adaptar"],
    "muse": ["muse", "pipa", "protocolo", "bug", "relatorio", "reclamacao",
             "travado", "tela preta", "caindo", "comandos admin",
             "comandos de administracao", "spawn", "nasci"],
}

SEGREDO = re.compile(
    r"(senha|token|chave|codigo de recuperacao|rcon)\s*[:=]?\s*\S+", re.I)
CPF = re.compile(r"\b\d{3}\.?\d{3}\.?\d{3}-?\d{2}\b")


def norm(texto):
    t = unicodedata.normalize("NFKD", str(texto or ""))
    t = "".join(c for c in t if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", t.lower()).strip()


def mascarar(texto):
    texto = SEGREDO.sub(lambda m: m.group(1) + ": [oculto]", str(texto or ""))
    return CPF.sub("[cpf oculto]", texto)


def tem_segredo(texto):
    return bool(SEGREDO.search(str(texto or "")) or CPF.search(str(texto or "")))


class IABless:
    def __init__(self, db_path=None, conhecimento=None):
        self.db_path = Path(db_path or DB_PADRAO)
        dados = json.loads(Path(conhecimento or CONHECIMENTO)
                           .read_text(encoding="utf-8"))
        self.intencoes = dados["intencoes"]
        self._db()

    # ---------- banco local (aprendizado + fila + protocolos) ----------
    def _db(self):
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(self.db_path)
        con.row_factory = sqlite3.Row
        con.executescript("""
        CREATE TABLE IF NOT EXISTS aprendido(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            pergunta TEXT, resposta TEXT, persona TEXT,
            aprovado_por TEXT, criado_em TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS fila_paulo(
            protocolo TEXT PRIMARY KEY, pergunta TEXT, persona TEXT,
            papel TEXT, status TEXT DEFAULT 'aguardando',
            criado_em TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS contador(id INTEGER PRIMARY KEY CHECK(id=1), n INTEGER);
        INSERT OR IGNORE INTO contador(id,n) VALUES(1,0);
        """)
        con.commit()
        return con

    def _protocolo(self, con):
        con.execute("UPDATE contador SET n=n+1 WHERE id=1")
        n = con.execute("SELECT n FROM contador WHERE id=1").fetchone()[0]
        return f"BBR-IA-{n:06d}"

    # ---------- roteamento ----------
    def persona_de(self, texto_norm, pedida="auto"):
        if pedida in PERSONAS:
            return pedida
        for persona, chaves in ROTA.items():
            if any(k in texto_norm for k in chaves):
                return persona
        return "patroa"

    # ---------- pontuação ----------
    @staticmethod
    def _pontos(texto_norm, chaves):
        pontos = 0
        for chave in chaves:
            chave = norm(chave)
            if chave and chave in texto_norm:
                pontos += 2 if " " in chave else 1
        return pontos

    def _buscar(self, texto_norm, persona):
        melhor, melhor_pontos = None, 0
        for item in self.intencoes:
            if item["persona"] not in (persona, "todas"):
                continue
            p = self._pontos(texto_norm, item["chaves"])
            if p > melhor_pontos:
                melhor, melhor_pontos = item, p
        con = self._db()
        for linha in con.execute(
                "SELECT pergunta,resposta,persona FROM aprendido"):
            if linha["persona"] not in (persona, "todas"):
                continue
            palavras = [w for w in norm(linha["pergunta"]).split() if len(w) > 3]
            p = self._pontos(texto_norm, palavras)
            if p > melhor_pontos:
                melhor = {"resposta": linha["resposta"], "acao": None}
                melhor_pontos = p
        con.close()
        return melhor, melhor_pontos

    # ---------- conversa ----------
    def responder(self, mensagem, persona="auto", papel="jogador"):
        """Devolve dict: persona, resposta, protocolo, precisa_aprovacao."""
        texto = norm(mensagem)
        quem = self.persona_de(texto, persona)

        if tem_segredo(mensagem):
            return self._saida(quem,
                "🔐 Não compartilhe senha, token ou código com ninguém — "
                "nem comigo. Eu ocultei o que você mandou e não guardei. "
                "Se era sua senha, troque ela. Como posso ajudar sem segredo?")

        if quem == "tila" and papel != "paulo":
            return self._saida(quem,
                "🧠 Eu sou a Tila, IA de construção do Bless Brasil, e só "
                "trabalho por ordem do Paulo (administração alta). "
                "Para ajuda no jogo, fale com a Patroa ou abra um ticket.")

        item, pontos = self._buscar(texto, quem)
        if item and pontos >= 1:
            return self._saida(quem, item["resposta"],
                               acao=item.get("acao"))

        # Não soube: protocolo + fila do Paulo, sem inventar.
        con = self._db()
        protocolo = self._protocolo(con)
        con.execute(
            "INSERT INTO fila_paulo(protocolo,pergunta,persona,papel) "
            "VALUES(?,?,?,?)",
            (protocolo, mascarar(mensagem)[:500], quem, papel))
        con.commit()
        con.close()
        return self._saida(quem,
            f"🤔 Isso eu ainda não sei responder com certeza, e não vou "
            f"inventar. Registrei seu protocolo {protocolo} para a equipe "
            f"do Bless Brasil. Se for urgente, abra um ticket no Discord "
            f"de Tickets com seu nick e um print.",
            protocolo=protocolo)

    @staticmethod
    def _saida(persona, resposta, protocolo=None, acao=None):
        return {
            "persona": persona,
            "nome": PERSONAS[persona],
            "resposta": resposta,
            "protocolo": protocolo,
            # Ação proposta nunca executa sozinha: Paulo aprova antes.
            "acao_proposta": acao,
            "precisa_aprovacao": bool(acao),
            "custo": 0,
        }

    # ---------- aprendizado aprovado pelo Paulo ----------
    def ensinar(self, pergunta, resposta, persona="todas", aprovado_por=None):
        if aprovado_por != "paulo":
            return {"ok": False,
                    "motivo": "Só o Paulo aprova o que a IA aprende."}
        if tem_segredo(pergunta) or tem_segredo(resposta):
            return {"ok": False, "motivo": "Segredo não entra na memória."}
        con = self._db()
        con.execute(
            "INSERT INTO aprendido(pergunta,resposta,persona,aprovado_por) "
            "VALUES(?,?,?,?)", (pergunta, resposta, persona, aprovado_por))
        con.execute(
            "UPDATE fila_paulo SET status='respondido' "
            "WHERE status='aguardando' AND lower(pergunta) LIKE ?",
            ("%" + norm(pergunta)[:40] + "%",))
        con.commit()
        con.close()
        return {"ok": True, "motivo": "Aprendido e valendo para todos."}

    def fila(self):
        con = self._db()
        linhas = [dict(r) for r in con.execute(
            "SELECT protocolo,pergunta,persona,papel,status,criado_em "
            "FROM fila_paulo ORDER BY protocolo DESC LIMIT 50")]
        con.close()
        return linhas


def main():
    ap = argparse.ArgumentParser(description="IA própria Bless (custo zero)")
    ap.add_argument("mensagem", nargs="*", help="pergunta para a IA")
    ap.add_argument("--persona", default="auto",
                    choices=["auto", "patroa", "tila", "muse"])
    ap.add_argument("--papel", default="jogador",
                    choices=["jogador", "staff", "paulo"])
    ap.add_argument("--fila", action="store_true",
                    help="mostra perguntas aguardando o Paulo")
    args = ap.parse_args()
    ia = IABless()
    if args.fila:
        for item in ia.fila():
            print(item["protocolo"], item["status"], "-", item["pergunta"])
        return
    saida = ia.responder(" ".join(args.mensagem) or "oi",
                         persona=args.persona, papel=args.papel)
    print(saida["nome"])
    print(saida["resposta"])
    if saida["protocolo"]:
        print("Protocolo:", saida["protocolo"])


if __name__ == "__main__":
    main()
