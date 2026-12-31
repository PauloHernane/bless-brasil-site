#!/usr/bin/env python3
"""Sistema de setagem de Streamer Oficial — Bless Brasil (Discord).

Registra a candidatura com os requisitos do Paulo (anúncio de
31/12/2026, Bless News Edição Nº 3 / BBR-NEWS-0002), gera protocolo
sequencial BBR-STREAM-000001 e só seta o cargo depois de aprovação
da staff E confirmação da setagem (comando mostrado antes, regra do
Paulo: nenhum cargo automático).

Cargo real conferido ao vivo em 31/12/2026 no Discord Principal:
  [📷] STREAMER  id 1586021564405780520 (1 membro: naiara_klug)
Canais: categoria 🎬STREAMERS🎬 1586021651051712623,
  📺・STREAMERS-OFICIAIS 1586947710689222686,
  🔴・LIVES-AO-VIVO 1586947694646001734,
  🎬・CLIPES-E-VÍDEOS 1586947697267581029,
  🎙️ SALA DOS STREAMERS (voz) 1586947700119703743.

Publicado em 31/12/2026 com autorização do Paulo: comando global
/streamer (o Principal está 100/100) e botões bbr_stream_* roteados
no backend do painel (discord_painel.py).
"""
import json, re, sqlite3, threading
from datetime import datetime, timezone
from urllib.parse import urlparse

GUILD_ID = "1585410202503741553"
CARGO_STREAMER_ID = "1586021564405780520"
CARGO_STREAMER_NOME = "[📷] STREAMER"
CANAL_STREAMERS_ID = "1586947710689222686"
IP_CIDADE = "144.217.64.5:6797"

# Requisitos registrados exatamente como o Paulo anunciou (31/12/2026).
# O mínimo de lives por semana ficou em branco no anúncio ("mínimo ___
# por semana") — NÃO inventado aqui: fica configurável e pendente de
# ele definir. Enquanto None, a staff avalia caso a caso.
REQUISITOS_PAULO = {
    "fonte": "Anúncio do Paulo em 31/12/2026 — Bless News Edição Nº 3 (BBR-NEWS-0002)",
    "pedimos": [
        "Lives com frequência, informando seus horários",
        "Divulgar o IP da cidade na descrição ou no overlay",
        "Respeitar as regras e manter boa postura dentro e fora da cidade",
        "Ter Discord e microfone",
    ],
    "minimo_lives_semana": None,  # pendente: Paulo definir
    "recebe": [
        "Divulgação do canal na cidade e nas redes do Bless Brasil",
        "Cargo de destaque no Discord ([📷] STREAMER)",
        "Vantagens dentro do jogo conforme as regras e aprovação da equipe (nunca automático)",
        "Prioridade em eventos e ações com a staff",
        "Parcerias e oportunidades conforme o canal crescer",
    ],
    "como_entrar": [
        "Entrar no Discord oficial",
        "Procurar a aba Streamers Oficiais",
        "Abrir ticket com o link do canal e os horários de live",
    ],
}

PLATAFORMAS = {
    "youtube.com": "YouTube", "www.youtube.com": "YouTube", "youtu.be": "YouTube",
    "twitch.tv": "Twitch", "www.twitch.tv": "Twitch",
    "tiktok.com": "TikTok", "www.tiktok.com": "TikTok",
    "kick.com": "Kick", "www.kick.com": "Kick",
    "facebook.com": "Facebook", "www.facebook.com": "Facebook",
    "instagram.com": "Instagram", "www.instagram.com": "Instagram",
}
CAMPOS_PROIBIDOS = {"senha", "password", "email", "cpf", "telefone", "celular",
                    "endereco", "endereço", "documento", "rg"}
RE_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
RE_CPF = re.compile(r"\b\d{3}\.?\d{3}\.?\d{3}-?\d{2}\b")
RE_FONE = re.compile(r"\b(?:\+?55\s?)?\(?\d{2}\)?\s?9\d{4}[- ]?\d{4}\b")
CARGOS_STAFF = {"fundador", "admin", "administrador", "admin master",
                "moderador", "staff", "owner", "dono"}


def _agora():
    return datetime.now(timezone.utc).isoformat()


class StreamerError(Exception):
    def __init__(self, msg, status=400):
        super().__init__(msg); self.status = status


class SistemaStreamer:
    def __init__(self, db_path="streamer.db", minimo_lives_semana=None):
        self.db_path = db_path
        self.minimo = (REQUISITOS_PAULO["minimo_lives_semana"]
                       if minimo_lives_semana is None else minimo_lives_semana)
        self._lock = threading.Lock()
        self._init_db()

    def _db(self):
        c = sqlite3.connect(self.db_path); c.row_factory = sqlite3.Row
        return c

    def _init_db(self):
        with self._lock, self._db() as c:
            c.executescript("""
            CREATE TABLE IF NOT EXISTS contador(id INTEGER PRIMARY KEY CHECK(id=1), valor INTEGER NOT NULL);
            INSERT OR IGNORE INTO contador VALUES(1,0);
            CREATE TABLE IF NOT EXISTS candidaturas(
              codigo TEXT PRIMARY KEY, nick TEXT NOT NULL, discord_id TEXT NOT NULL,
              plataforma TEXT NOT NULL, canal_url TEXT NOT NULL,
              lives_semana INTEGER NOT NULL, horarios TEXT NOT NULL,
              aceites TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pendente',
              criado_em TEXT NOT NULL, decidido_por TEXT, decidido_em TEXT,
              motivo TEXT, setado_em TEXT, setado_por TEXT, revogado_em TEXT);
            CREATE TABLE IF NOT EXISTS historico(
              id INTEGER PRIMARY KEY AUTOINCREMENT, codigo TEXT NOT NULL,
              evento TEXT NOT NULL, ator TEXT, detalhe TEXT, em TEXT NOT NULL);
            """)

    # ---------- registro ----------
    def registrar(self, nick, discord_id, canal_url, lives_semana, horarios,
                  aceites, extras=None):
        extras = extras or {}
        proibidos = CAMPOS_PROIBIDOS & {str(k).lower() for k in extras}
        if proibidos:
            raise StreamerError(f"campo proibido (dado pessoal): {sorted(proibidos)}")
        nick = (nick or "").strip()
        if not (2 <= len(nick) <= 32):
            raise StreamerError("nick inválido")
        if not re.fullmatch(r"\d{15,20}", str(discord_id or "")):
            raise StreamerError("discord_id inválido (precisa do ID numérico)")
        host = (urlparse(canal_url or "").hostname or "").lower()
        if host not in PLATAFORMAS or not canal_url.startswith("https://"):
            raise StreamerError("link do canal inválido: use YouTube, Twitch, TikTok, Kick, Facebook ou Instagram (https)")
        try:
            lives = int(lives_semana)
        except (TypeError, ValueError):
            raise StreamerError("lives_semana precisa ser número")
        if not (1 <= lives <= 14):
            raise StreamerError("lives_semana fora do intervalo 1–14")
        if self.minimo is not None and lives < self.minimo:
            raise StreamerError(f"abaixo do mínimo de {self.minimo} lives/semana definido pelo Paulo")
        horarios = (horarios or "").strip()
        if len(horarios) < 3:
            raise StreamerError("informe os horários de live")
        for texto in (nick, horarios, canal_url):
            if RE_EMAIL.search(texto) or RE_CPF.search(texto) or RE_FONE.search(texto):
                raise StreamerError("dado pessoal detectado (email/CPF/telefone) — não registrar")
        obrigatorios = {"divulgar_ip", "respeitar_regras", "discord_microfone",
                        "lives_frequentes"}
        aceites = set(aceites or [])
        faltando = obrigatorios - aceites
        if faltando:
            raise StreamerError(f"requisitos do Paulo não aceitos: {sorted(faltando)}")
        with self._lock, self._db() as c:
            c.execute("BEGIN IMMEDIATE")
            aberta = c.execute(
                "SELECT codigo FROM candidaturas WHERE discord_id=? AND status IN ('pendente','aprovado','setado')",
                (str(discord_id),)).fetchone()
            if aberta:
                c.rollback()
                raise StreamerError(f"já existe candidatura aberta: {aberta['codigo']}", 409)
            c.execute("UPDATE contador SET valor=valor+1 WHERE id=1")
            n = c.execute("SELECT valor FROM contador WHERE id=1").fetchone()[0]
            codigo = f"BBR-STREAM-{n:06d}"
            c.execute(
                "INSERT INTO candidaturas(codigo,nick,discord_id,plataforma,canal_url,"
                "lives_semana,horarios,aceites,criado_em) VALUES(?,?,?,?,?,?,?,?,?)",
                (codigo, nick, str(discord_id), PLATAFORMAS[host], canal_url,
                 lives, horarios, json.dumps(sorted(aceites)), _agora()))
            c.execute("INSERT INTO historico(codigo,evento,ator,detalhe,em) VALUES(?,?,?,?,?)",
                      (codigo, "criada", nick, f"{PLATAFORMAS[host]} {lives}x/semana", _agora()))
            c.commit()
        return self.obter(codigo)

    def obter(self, codigo):
        with self._db() as c:
            r = c.execute("SELECT * FROM candidaturas WHERE codigo=?", (codigo,)).fetchone()
        if not r:
            raise StreamerError("código não encontrado", 404)
        d = dict(r); d["aceites"] = json.loads(d["aceites"])
        d["comando_setagem"] = self.comando_setagem(d)
        return d

    def listar(self, status=None):
        q, args = "SELECT * FROM candidaturas", []
        if status:
            q += " WHERE status=?"; args.append(status)
        q += " ORDER BY codigo"
        with self._db() as c:
            rows = [dict(r) for r in c.execute(q, args)]
            cont = {r[0]: r[1] for r in c.execute(
                "SELECT status,COUNT(*) FROM candidaturas GROUP BY status")}
        for d in rows:
            d["aceites"] = json.loads(d["aceites"])
        return {"candidaturas": rows, "contagens": cont}

    def historico(self, codigo):
        self.obter(codigo)
        with self._db() as c:
            return [dict(r) for r in c.execute(
                "SELECT evento,ator,detalhe,em FROM historico WHERE codigo=? ORDER BY id",
                (codigo,))]

    # ---------- decisão + setagem (2 passos, nada automático) ----------
    @staticmethod
    def comando_setagem(cand):
        """Comando funcional mostrado ao Paulo/staff ANTES de setar."""
        return (f"PUT /guilds/{GUILD_ID}/members/{cand['discord_id']}"
                f"/roles/{CARGO_STREAMER_ID}  # setar {CARGO_STREAMER_NOME} em {cand['nick']}")

    def _exigir_staff(self, ator_cargos):
        cargos = {str(x).lower() for x in (ator_cargos or [])}
        if not (cargos & CARGOS_STAFF):
            raise StreamerError("só staff (fundador/admin/moderador) decide streamer", 403)

    def decidir(self, codigo, aprovar, ator_id, ator_nome, ator_cargos, motivo=""):
        self._exigir_staff(ator_cargos)
        cand = self.obter(codigo)
        if cand["status"] != "pendente":
            raise StreamerError(f"candidatura já decidida ({cand['status']})", 409)
        novo = "aprovado" if aprovar else "recusado"
        with self._lock, self._db() as c:
            c.execute("UPDATE candidaturas SET status=?,decidido_por=?,decidido_em=?,motivo=? WHERE codigo=?",
                      (novo, f"{ator_nome} ({ator_id})", _agora(), motivo, codigo))
            c.execute("INSERT INTO historico(codigo,evento,ator,detalhe,em) VALUES(?,?,?,?,?)",
                      (codigo, novo, ator_nome, motivo, _agora()))
            c.commit()
        return self.obter(codigo)

    def confirmar_setagem(self, codigo, ator_id, ator_nome, ator_cargos,
                          executar=None):
        """Segundo passo: só aqui o cargo é setado, via callback da API.

        `executar(metodo, caminho)` deve chamar a API do Discord com o
        bot. Sem callback, nada é setado (modo conferência)."""
        self._exigir_staff(ator_cargos)
        cand = self.obter(codigo)
        if cand["status"] != "aprovado":
            raise StreamerError(f"setagem exige status aprovado (atual: {cand['status']})", 409)
        caminho = f"/guilds/{GUILD_ID}/members/{cand['discord_id']}/roles/{CARGO_STREAMER_ID}"
        if executar is None:
            return {"codigo": codigo, "setado": False,
                    "comando_para_conferir": self.comando_setagem(cand),
                    "aviso": "nada setado: aguardando confirmação com execução"}
        status = executar("PUT", caminho)
        if status not in (200, 201, 204):
            raise StreamerError(f"Discord recusou a setagem (HTTP {status})", 502)
        with self._lock, self._db() as c:
            c.execute("UPDATE candidaturas SET status='setado',setado_em=?,setado_por=? WHERE codigo=?",
                      (_agora(), f"{ator_nome} ({ator_id})", codigo))
            c.execute("INSERT INTO historico(codigo,evento,ator,detalhe,em) VALUES(?,?,?,?,?)",
                      (codigo, "setado", ator_nome, CARGO_STREAMER_NOME, _agora()))
            c.commit()
        return {"codigo": codigo, "setado": True, "cargo": CARGO_STREAMER_NOME,
                "anuncio_sugerido": self.payload_anuncio(self.obter(codigo))}

    def revogar(self, codigo, ator_id, ator_nome, ator_cargos, motivo="",
                executar=None):
        self._exigir_staff(ator_cargos)
        cand = self.obter(codigo)
        if cand["status"] != "setado":
            raise StreamerError(f"só revoga quem está setado (atual: {cand['status']})", 409)
        caminho = f"/guilds/{GUILD_ID}/members/{cand['discord_id']}/roles/{CARGO_STREAMER_ID}"
        if executar is not None:
            status = executar("DELETE", caminho)
            if status not in (200, 201, 204):
                raise StreamerError(f"Discord recusou revogar (HTTP {status})", 502)
        with self._lock, self._db() as c:
            c.execute("UPDATE candidaturas SET status='revogado',revogado_em=?,motivo=? WHERE codigo=?",
                      (_agora(), motivo, codigo))
            c.execute("INSERT INTO historico(codigo,evento,ator,detalhe,em) VALUES(?,?,?,?,?)",
                      (codigo, "revogado", ator_nome, motivo, _agora()))
            c.commit()
        return self.obter(codigo)

    # ---------- payloads Discord ----------
    def payload_staff(self, cand):
        return {
            "content": f"🎬 **Nova candidatura de Streamer Oficial** — `{cand['codigo']}`",
            "embeds": [{
                "title": f"{cand['nick']} • {cand['plataforma']}",
                "description": (f"Canal: {cand['canal_url']}\n"
                                f"Lives: {cand['lives_semana']}x/semana — {cand['horarios']}\n"
                                f"Requisitos aceitos: {', '.join(cand['aceites'])}\n"
                                f"Setagem (conferir antes): `{self.comando_setagem(cand)}`"),
                "color": 0x7C3AED,
                "footer": {"text": f"{cand['codigo']} • requisitos do Paulo (BBR-NEWS-0002)"},
            }],
            "components": [{"type": 1, "components": [
                {"type": 2, "style": 3, "label": "✅ Aprovar",
                 "custom_id": f"bbr_stream_aprovar:{cand['codigo']}"},
                {"type": 2, "style": 4, "label": "❌ Recusar",
                 "custom_id": f"bbr_stream_recusar:{cand['codigo']}"},
                {"type": 2, "style": 1, "label": "📋 Histórico",
                 "custom_id": f"bbr_stream_historico:{cand['codigo']}"},
            ]}],
        }

    def payload_anuncio(self, cand):
        return {
            "content": (f"🎬 **Novo Streamer Oficial do Bless Brasil!**\n"
                        f"<@{cand['discord_id']}> ({cand['nick']}) agora é {CARGO_STREAMER_NOME}.\n"
                        f"Canal ({cand['plataforma']}): {cand['canal_url']}\n"
                        f"Lives {cand['lives_semana']}x/semana — {cand['horarios']}\n"
                        f"IP da cidade: {IP_CIDADE} • Protocolo `{cand['codigo']}`"),
            "allowed_mentions": {"users": [cand["discord_id"]]},
        }

    def tratar_interacao(self, custom_id, ator_id, ator_nome, ator_cargos,
                         executar=None):
        m = re.fullmatch(r"bbr_stream_(aprovar|recusar|setar|historico):(BBR-STREAM-\d{6})",
                         custom_id or "")
        if not m:
            raise StreamerError("interação desconhecida", 404)
        acao, codigo = m.groups()
        if acao == "historico":
            self._exigir_staff(ator_cargos)
            return {"codigo": codigo, "historico": self.historico(codigo)}
        if acao in ("aprovar", "recusar"):
            cand = self.decidir(codigo, acao == "aprovar", ator_id, ator_nome, ator_cargos)
            resp = {"codigo": codigo, "status": cand["status"]}
            if cand["status"] == "aprovado":
                resp["proximo_passo"] = ("conferir e confirmar a setagem: "
                                         + self.comando_setagem(cand))
                resp["botao_setar"] = f"bbr_stream_setar:{codigo}"
            return resp
        return self.confirmar_setagem(codigo, ator_id, ator_nome, ator_cargos,
                                      executar=executar)


def definicao_comando():
    """Comando global /streamer (Principal no teto de 100 comandos)."""
    def opt(nome, desc, tipo=3, obrig=False, choices=None):
        o = {"name": nome, "description": desc[:100], "type": tipo,
             "required": obrig}
        if choices:
            o["choices"] = [{"name": c, "value": c} for c in choices]
        return o
    return {
        "name": "streamer", "type": 1, "dm_permission": False,
        "description": "Streamer Oficial: registrar, listar e setagem (staff)",
        "options": [
            opt("acao", "O que fazer", obrig=True, choices=[
                "ajuda", "registrar", "listar", "aprovar", "recusar",
                "setar", "revogar", "historico", "titulo-lideres",
                "perfil"]),
            opt("nick", "Seu nick na cidade (registrar)"),
            opt("canal", "Link do canal: YouTube/Twitch/TikTok/Kick/Facebook/Instagram"),
            opt("lives", "Lives por semana (1-14)", tipo=4),
            opt("horarios", "Dias e horários das lives"),
            opt("divulgar_ip", "Aceito divulgar o IP na descrição/overlay", tipo=5),
            opt("respeitar_regras", "Aceito respeitar as regras e a postura", tipo=5),
            opt("discord_microfone", "Tenho Discord e microfone", tipo=5),
            opt("lives_frequentes", "Farei lives com frequência", tipo=5),
            opt("codigo", "Código BBR-STREAM-000001 (staff)"),
            opt("motivo", "Motivo da decisão/revogação (staff)"),
        ],
    }


if __name__ == "__main__":
    print(json.dumps(REQUISITOS_PAULO, ensure_ascii=False, indent=2))
