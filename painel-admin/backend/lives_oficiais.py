#!/usr/bin/env python3
"""Espaço oficial de divulgação de lives — Bless Brasil.

Um registro só alimenta os três lugares:
  • Site: feed JSON (ao vivo / próximas / encerradas) para a página
    de lives (prévia em bastidores, publicação separada).
  • Discord: embed pronto para 🔴・LIVES-AO-VIVO
    (1586947694646001734, categoria 🎬STREAMERS🎬), com botão Assistir.
  • Jogo: texto de anúncio da cidade pela ponte painel→jogo que já
    existe (/anuncio), sem inventar formato novo.

Regras: só streamer oficial aprovado/setado divulga (conferência via
callback `streamer_aprovado(discord_id)` ligado ao sistema
BBR-STREAM); protocolo sequencial BBR-LIVE-000001; anti-spam de
anúncio por streamer; sem dado pessoal; nada é publicado sozinho —
os payloads são gerados para a staff/bot enviar após aprovação.
"""
import json, re, sqlite3, threading
from datetime import datetime, timezone, timedelta
from urllib.parse import urlparse

GUILD_ID = "1585410202503741553"
CANAL_LIVES_ID = "1586947694646001734"       # 🔴・LIVES-AO-VIVO
CANAL_STREAMERS_ID = "1586947710689222686"   # 📺・STREAMERS-OFICIAIS
IP_CIDADE = "144.217.64.5:6797"
COOLDOWN_ANUNCIO_HORAS = 2  # configurável; evita spam no Discord/jogo

PLATAFORMAS = {
    "youtube.com": "YouTube", "www.youtube.com": "YouTube", "youtu.be": "YouTube",
    "twitch.tv": "Twitch", "www.twitch.tv": "Twitch",
    "tiktok.com": "TikTok", "www.tiktok.com": "TikTok",
    "kick.com": "Kick", "www.kick.com": "Kick",
    "facebook.com": "Facebook", "www.facebook.com": "Facebook",
    "instagram.com": "Instagram", "www.instagram.com": "Instagram",
}
RE_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
RE_CPF = re.compile(r"\b\d{3}\.?\d{3}\.?\d{3}-?\d{2}\b")
RE_FONE = re.compile(r"\b(?:\+?55\s?)?\(?\d{2}\)?\s?9\d{4}[- ]?\d{4}\b")


def _agora():
    return datetime.now(timezone.utc)


class LiveError(Exception):
    def __init__(self, msg, status=400):
        super().__init__(msg); self.status = status


class EspacoLives:
    def __init__(self, db_path="lives.db", streamer_aprovado=None,
                 cooldown_horas=COOLDOWN_ANUNCIO_HORAS):
        self.db_path = db_path
        self.streamer_aprovado = streamer_aprovado  # callable(discord_id)->bool
        self.cooldown = timedelta(hours=cooldown_horas)
        self._lock = threading.Lock()
        self._anchor = self._db() if db_path == ":memory:" else None
        self._init_db()

    def _db(self):
        if self.db_path == ":memory:":
            c = sqlite3.connect("file:lives_mem?mode=memory&cache=shared", uri=True)
        else:
            c = sqlite3.connect(self.db_path)
        c.row_factory = sqlite3.Row
        return c

    def _init_db(self):
        with self._lock, self._db() as c:
            c.executescript("""
            CREATE TABLE IF NOT EXISTS contador(id INTEGER PRIMARY KEY CHECK(id=1), valor INTEGER NOT NULL);
            INSERT OR IGNORE INTO contador VALUES(1,0);
            CREATE TABLE IF NOT EXISTS lives(
              codigo TEXT PRIMARY KEY, nick TEXT NOT NULL, discord_id TEXT NOT NULL,
              plataforma TEXT NOT NULL, url TEXT NOT NULL, titulo TEXT NOT NULL,
              cidade TEXT NOT NULL DEFAULT 'Brasília',
              status TEXT NOT NULL DEFAULT 'agendada',
              inicio_previsto TEXT, criada_em TEXT NOT NULL,
              ao_vivo_em TEXT, encerrada_em TEXT, anunciado_em TEXT);
            """)

    # ---------- registro ----------
    def registrar(self, nick, discord_id, url, titulo, cidade="Brasília",
                  inicio_previsto=None):
        nick, titulo = (nick or "").strip(), (titulo or "").strip()
        if not (2 <= len(nick) <= 32):
            raise LiveError("nick inválido")
        if not re.fullmatch(r"\d{15,20}", str(discord_id or "")):
            raise LiveError("discord_id inválido")
        if self.streamer_aprovado is not None and not self.streamer_aprovado(str(discord_id)):
            raise LiveError("só streamer oficial aprovado/setado divulga live aqui", 403)
        host = (urlparse(url or "").hostname or "").lower()
        if host not in PLATAFORMAS or not url.startswith("https://"):
            raise LiveError("link da live inválido (YouTube/Twitch/TikTok/Kick/Facebook/Instagram, https)")
        if not (3 <= len(titulo) <= 120):
            raise LiveError("título da live: 3–120 caracteres")
        if cidade not in ("Brasília", "Rio de Janeiro", "Goiás"):
            raise LiveError("cidade inválida")
        for t in (nick, titulo, url):
            if RE_EMAIL.search(t) or RE_CPF.search(t) or RE_FONE.search(t):
                raise LiveError("dado pessoal detectado — não registrar")
        with self._lock, self._db() as c:
            c.execute("BEGIN IMMEDIATE")
            aberta = c.execute(
                "SELECT codigo FROM lives WHERE discord_id=? AND status IN ('agendada','ao_vivo')",
                (str(discord_id),)).fetchone()
            if aberta:
                c.rollback()
                raise LiveError(f"já existe live aberta: {aberta['codigo']}", 409)
            c.execute("UPDATE contador SET valor=valor+1 WHERE id=1")
            n = c.execute("SELECT valor FROM contador WHERE id=1").fetchone()[0]
            codigo = f"BBR-LIVE-{n:06d}"
            c.execute(
                "INSERT INTO lives(codigo,nick,discord_id,plataforma,url,titulo,cidade,"
                "inicio_previsto,criada_em) VALUES(?,?,?,?,?,?,?,?,?)",
                (codigo, nick, str(discord_id), PLATAFORMAS[host], url, titulo,
                 cidade, inicio_previsto, _agora().isoformat()))
            c.commit()
        return self.obter(codigo)

    def obter(self, codigo):
        with self._db() as c:
            r = c.execute("SELECT * FROM lives WHERE codigo=?", (codigo,)).fetchone()
        if not r:
            raise LiveError("live não encontrada", 404)
        return dict(r)

    def _mudar(self, codigo, de, para, campo=None):
        live = self.obter(codigo)
        if live["status"] not in de:
            raise LiveError(f"transição inválida: {live['status']} → {para}", 409)
        sets = "status=?"
        args = [para]
        if campo:
            sets += f",{campo}=?"; args.append(_agora().isoformat())
        args.append(codigo)
        with self._lock, self._db() as c:
            c.execute(f"UPDATE lives SET {sets} WHERE codigo=?", args)
            c.commit()
        return self.obter(codigo)

    def entrar_ao_vivo(self, codigo):
        return self._mudar(codigo, ("agendada",), "ao_vivo", "ao_vivo_em")

    def encerrar(self, codigo):
        return self._mudar(codigo, ("agendada", "ao_vivo"), "encerrada", "encerrada_em")

    def cancelar(self, codigo):
        return self._mudar(codigo, ("agendada",), "cancelada", "encerrada_em")

    # ---------- feed do site ----------
    def feed_site(self, limite_encerradas=10):
        with self._db() as c:
            rows = [dict(r) for r in c.execute("SELECT * FROM lives ORDER BY codigo DESC")]
        def pub(l):
            return {k: l[k] for k in ("codigo", "nick", "plataforma", "url",
                    "titulo", "cidade", "status", "inicio_previsto", "ao_vivo_em")}
        return {
            "atualizado_em": _agora().isoformat(),
            "ip_cidade": IP_CIDADE,
            "ao_vivo": [pub(l) for l in rows if l["status"] == "ao_vivo"],
            "proximas": [pub(l) for l in reversed(rows) if l["status"] == "agendada"],
            "encerradas": [pub(l) for l in rows if l["status"] == "encerrada"][:limite_encerradas],
        }

    # ---------- anúncio Discord + jogo (com anti-spam) ----------
    def payloads_anuncio(self, codigo, marcar_anunciado=True):
        live = self.obter(codigo)
        if live["status"] != "ao_vivo":
            raise LiveError("anúncio só quando a live está ao vivo", 409)
        with self._db() as c:
            ultimo = c.execute(
                "SELECT MAX(anunciado_em) FROM lives WHERE discord_id=? AND anunciado_em IS NOT NULL",
                (live["discord_id"],)).fetchone()[0]
        if ultimo:
            quando = datetime.fromisoformat(ultimo)
            if _agora() - quando < self.cooldown:
                raise LiveError(
                    f"anti-spam: último anúncio há pouco; aguardar {self.cooldown} entre anúncios", 429)
        discord = {
            "channel_id": CANAL_LIVES_ID,
            "content": f"🔴 **AO VIVO AGORA — {live['nick']}** no Bless Brasil {live['cidade']}!",
            "embeds": [{
                "title": live["titulo"],
                "description": (f"Título: [📷] STREAMER OFICIAL (autorizado pela administração)\n"
                                f"Streamer: <@{live['discord_id']}> ({live['nick']})\n"
                                f"Plataforma: {live['plataforma']} • Cidade: {live['cidade']}\n"
                                f"IP: {IP_CIDADE}"),
                "color": 0xE11D48, "url": live["url"],
                "footer": {"text": f"{live['codigo']} • Lives oficiais Bless Brasil"},
            }],
            "components": [{"type": 1, "components": [
                {"type": 2, "style": 5, "label": "▶️ Assistir à live", "url": live["url"]},
                {"type": 2, "style": 5, "label": "📺 Streamers Oficiais",
                 "url": f"https://discord.com/channels/{GUILD_ID}/{CANAL_STREAMERS_ID}"},
            ]}],
            "allowed_mentions": {"parse": []},  # sem ping em massa por padrão
        }
        jogo = {
            "via": "ponte painel→jogo (/anuncio existente)",
            "texto": (f"[LIVE OFICIAL] {live['nick']} esta AO VIVO no {live['plataforma']}: "
                      f"{live['titulo']} — assista e venha para a cidade! IP {IP_CIDADE}"),
        }
        if marcar_anunciado:
            with self._lock, self._db() as c:
                c.execute("UPDATE lives SET anunciado_em=? WHERE codigo=?",
                          (_agora().isoformat(), codigo))
                c.commit()
        return {"discord": discord, "jogo": jogo, "site": self.feed_site()}


def definicao_comando():
    """Comando global /live (Principal no teto de 100 comandos)."""
    def opt(nome, desc, tipo=3, obrig=False, choices=None):
        o = {"name": nome, "description": desc[:100], "type": tipo,
             "required": obrig}
        if choices:
            o["choices"] = [{"name": c, "value": c} for c in choices]
        return o
    return {
        "name": "live", "type": 1, "dm_permission": False,
        "description": "Lives oficiais: agendar, entrar ao vivo e encerrar",
        "options": [
            opt("acao", "O que fazer", obrig=True, choices=[
                "ajuda", "agendar", "aovivo", "encerrar", "cancelar",
                "listar"]),
            opt("titulo", "Título da live (agendar)"),
            opt("link", "Link da live (YouTube/Twitch/TikTok/Kick/Facebook/Instagram)"),
            opt("nick", "Seu nick na cidade (agendar)"),
            opt("cidade", "Cidade da live", choices=[
                "Brasília", "Rio de Janeiro", "Goiás"]),
            opt("codigo", "Código BBR-LIVE-000001"),
        ],
    }


if __name__ == "__main__":
    print(json.dumps(EspacoLives(":memory:").feed_site(), ensure_ascii=False, indent=2))
