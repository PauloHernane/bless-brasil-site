#!/usr/bin/env python3
"""Musica nas salas SPOTIFY do Discord Bless Brasil.

Fontes LEGAIS apenas:
- Radios publicas de streaming aberto (SomaFM e Radio Paradise), que
  oferecem os streams para ouvir.
- Link DIRETO de audio (mp3/ogg/opus/m3u8) que o jogador mandar, por
  exemplo uma radio ou arquivo proprio dele.

Nao baixa nem extrai audio de Spotify/YouTube/etc.: o Spotify nao
permite tocar o catalogo dele por bot de Discord. As SALAS se chamam
SPOTIFY (pedido do Paulo); a fonte e radio/link direto legal.

O player roda num cliente discord.py proprio (gateway de voz) dentro
do mesmo backend, quando DISCORD_BOT_TOKEN esta no host e as
dependencias (requirements.txt) foram instaladas. Sem token/deps, os
comandos respondem explicando o que falta e a fila continua valendo.
"""
import asyncio
import os
import re
import threading
import time
import urllib.parse
from collections import deque

ESTACOES = {
    "radio-paradise": ("📻 RÁDIO PARADISE — PRINCIPAL",
                       "https://stream.radioparadise.com/mp3-192"),
    "radio-paradise-calma": ("📻 RÁDIO PARADISE — CALMA",
                             "https://stream.radioparadise.com/mellow-192"),
    "somafm-groove": ("🎧 SOMAFM GROOVE SALAD (CHILL)",
                      "https://ice1.somafm.com/groovesalad-128-mp3"),
    "somafm-fluido": ("🎧 SOMAFM FLUID (HIP-HOP INSTRUMENTAL)",
                      "https://ice1.somafm.com/fluid-128-mp3"),
    "somafm-soul": ("🎧 SOMAFM SEVEN INCH SOUL",
                    "https://ice1.somafm.com/7soul-128-mp3"),
    "somafm-anos70": ("🎧 SOMAFM LEFT COAST 70S",
                      "https://ice1.somafm.com/seventies-128-mp3"),
    "somafm-lounge": ("🎧 SOMAFM ILLINOIS STREET LOUNGE",
                      "https://ice1.somafm.com/illstreet-128-mp3"),
    "somafm-agente": ("🎧 SOMAFM SECRET AGENT (LOUNGE)",
                      "https://ice1.somafm.com/secretagent-128-mp3"),
    "somafm-sertanejo": ("🎧 SOMAFM BOOT LIQUOR (AMERICANA)",
                         "https://ice1.somafm.com/bootliquor-128-mp3"),
    "somafm-relax": ("🎧 SOMAFM DRONE ZONE (RELAX)",
                     "https://ice1.somafm.com/dronezone-128-mp3"),
}
ESCOLHAS_ESTACAO = [{"name": nome[:100], "value": chave}
                    for chave, (nome, _url) in ESTACOES.items()]

_EXT_AUDIO = (".mp3", ".ogg", ".oga", ".opus", ".m4a", ".aac", ".wav",
              ".flac", ".m3u8", ".pls")
_BLOQUEADOS = ("spotify.com", "youtube.com", "youtu.be", "music.youtube",
               "deezer.com", "tidal.com", "soundcloud.com",
               "music.apple.com", "amazon.com/music")


def validar_link(link):
    """Link direto de audio legal. Retorna (titulo, url) ou ValueError."""
    link = str(link or "").strip()
    if not link:
        raise ValueError("MANDE UMA ESTAÇÃO OU UM LINK DIRETO DE ÁUDIO.")
    parsed = urllib.parse.urlparse(link)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("LINK INVÁLIDO: MANDE O ENDEREÇO COMPLETO "
                         "COMEÇANDO COM https://")
    host = parsed.netloc.lower()
    if any(b in host for b in _BLOQUEADOS):
        raise ValueError(
            "ESSE SERVIÇO NÃO PERMITE TOCAR PELO BOT. USE UMA ESTAÇÃO "
            "DA LISTA (`/tocar estacao:...`) OU LINK DIRETO DE RÁDIO/"
            "ÁUDIO (MP3/OGG/M3U8). AS SALAS SE CHAMAM SPOTIFY, MAS A "
            "FONTE É RÁDIO LEGAL.")
    caminho = parsed.path.lower()
    if not caminho.endswith(_EXT_AUDIO) and "stream" not in caminho \
            and "radio" not in caminho and "/live" not in caminho:
        raise ValueError(
            "SÓ ACEITO LINK DIRETO DE ÁUDIO/RÁDIO (TERMINANDO EM .MP3, "
            ".OGG, .OPUS, .M3U8 OU ENDEREÇO DE STREAM).")
    titulo = urllib.parse.unquote(caminho.rsplit("/", 1)[-1]) or host
    return (f"🔗 {titulo[:70]} ({host})", link)


def resolver_pedido(estacao=None, link=None):
    if link:
        return validar_link(link)
    chave = str(estacao or "radio-paradise").strip().lower()
    if chave not in ESTACOES:
        raise ValueError("ESTAÇÃO NÃO ENCONTRADA. ESCOLHA UMA DA LISTA "
                         "DO `/tocar`.")
    return ESTACOES[chave]


class Sala:
    """Fila de uma guild (o bot fica numa sala SPOTIFY por servidor)."""

    def __init__(self):
        self.fila = deque()
        self.atual = None          # dict titulo/url/pedido_por/canal_id
        self.volume = 70           # 0-100
        self.pausado = False
        self.canal_id = None
        self.erro = None

    def texto(self):
        linhas = ["🎵 **SPOTIFY — BLESS BRASIL**"]
        if self.atual:
            estado = "⏸️ PAUSADO" if self.pausado else "▶️ TOCANDO"
            linhas.append(f"{estado}: **{self.atual['titulo']}** "
                          f"(pedido de {self.atual['pedido_por']})")
        else:
            linhas.append("NADA TOCANDO AGORA. ENTRE NUMA SALA **SPOTIFY** "
                          "E USE `/tocar`.")
        linhas.append(f"🔊 VOLUME: **{self.volume}%**")
        if self.fila:
            linhas.append("**FILA:**")
            for i, item in enumerate(list(self.fila)[:10], 1):
                linhas.append(f"{i}. {item['titulo']} "
                              f"({item['pedido_por']})")
            if len(self.fila) > 10:
                linhas.append(f"… E MAIS {len(self.fila) - 10} NA FILA.")
        else:
            linhas.append("FILA VAZIA.")
        linhas.append("COMANDOS: `/tocar` `/fila` `/pular` `/pausar` "
                      "`/continuar` `/parar-musica` `/volume`")
        return "\n".join(linhas)


SALAS = {}
_LOCK = threading.Lock()


def sala(guild_id):
    with _LOCK:
        return SALAS.setdefault(str(guild_id), Sala())


def _token():
    bruto = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
    return bruto.removeprefix("Bot ").strip()


def dependencias_ok():
    try:
        import discord  # noqa: F401
        import imageio_ffmpeg  # noqa: F401
        return True
    except Exception:
        return False


ESTADO = {"player": "desligado", "erro": None}


def status():
    return {"musica_spotify": True,
            "musica_player": ESTADO["player"],
            "musica_token": bool(_token()),
            "musica_dependencias": dependencias_ok(),
            "musica_estacoes": len(ESTACOES)}


# ---------------- Player de voz (discord.py) ----------------
_CLIENT = None
_LOOP = None
_INICIADO = False


def _ffmpeg_exe():
    import shutil
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def iniciar_player():
    global _INICIADO
    if _INICIADO:
        return False
    _INICIADO = True
    if not _token():
        ESTADO["player"] = "aguardando DISCORD_BOT_TOKEN no Render"
        print("[musica] sem DISCORD_BOT_TOKEN: player desligado",
              flush=True)
        return False
    if not dependencias_ok():
        ESTADO["player"] = "sem dependencias (requirements.txt)"
        print("[musica] discord.py/imageio-ffmpeg nao instalados",
              flush=True)
        return False
    threading.Thread(target=_rodar_cliente, daemon=True,
                     name="musica-spotify").start()
    return True


def _rodar_cliente():
    global _CLIENT, _LOOP
    import discord

    intents = discord.Intents.none()
    intents.guilds = True
    intents.voice_states = True
    _CLIENT = discord.Client(intents=intents)
    _LOOP = asyncio.new_event_loop()
    asyncio.set_event_loop(_LOOP)

    @_CLIENT.event
    async def on_ready():
        ESTADO["player"] = "ligado (salas SPOTIFY)"
        ESTADO["erro"] = None
        print("[musica] player ligado nas salas SPOTIFY", flush=True)

    try:
        _LOOP.run_until_complete(_CLIENT.start(_token()))
    except Exception as exc:
        ESTADO["player"] = "erro ao ligar"
        ESTADO["erro"] = type(exc).__name__
        print(f"[musica] player caiu: {type(exc).__name__}", flush=True)


def _agendar(corrotina):
    if _LOOP is None or _CLIENT is None:
        return False
    asyncio.run_coroutine_threadsafe(corrotina, _LOOP)
    return True


async def _tocar_proxima(guild_id):
    import discord
    s = sala(guild_id)
    guild = _CLIENT.get_guild(int(guild_id))
    if guild is None:
        return
    vc = guild.voice_client
    if vc is None or not vc.is_connected():
        s.atual = None
        return
    if not s.fila:
        s.atual = None
        s.pausado = False
        return
    item = s.fila.popleft()
    s.atual = item
    s.pausado = False
    fonte = discord.FFmpegOpusAudio(
        item["url"], executable=_ffmpeg_exe(),
        before_options=("-reconnect 1 -reconnect_streamed 1 "
                        "-reconnect_delay_max 5"),
        options=f"-vn -filter:a volume={s.volume / 100:.2f}")

    def depois(erro):
        if erro:
            s.erro = type(erro).__name__
        _agendar(_tocar_proxima(guild_id))

    try:
        vc.play(fonte, after=depois)
    except Exception as exc:
        s.erro = type(exc).__name__
        s.atual = None


async def _entrar_e_tocar(guild_id, canal_id):
    guild = _CLIENT.get_guild(int(guild_id))
    if guild is None:
        return
    canal = guild.get_channel(int(canal_id))
    if canal is None:
        return
    vc = guild.voice_client
    if vc is None:
        vc = await canal.connect()
    elif vc.channel.id != canal.id:
        await vc.move_to(canal)
    s = sala(guild_id)
    s.canal_id = str(canal_id)
    if not vc.is_playing() and not vc.is_paused():
        await _tocar_proxima(guild_id)


def canal_voz_do_membro(guild_id, user_id):
    """Canal de voz onde o membro esta (pelo cliente de voz), ou None."""
    if _CLIENT is None:
        return None
    guild = _CLIENT.get_guild(int(guild_id))
    if guild is None:
        return None
    membro = guild.get_member(int(user_id))
    if membro is None or membro.voice is None or membro.voice.channel is None:
        return None
    canal = membro.voice.channel
    return {"id": str(canal.id), "nome": canal.name}


def pedir(guild_id, user_id, pedido_por, estacao=None, link=None):
    """Enfileira e (se possivel) entra na sala SPOTIFY do jogador."""
    titulo, url = resolver_pedido(estacao, link)
    s = sala(guild_id)
    item = {"titulo": titulo, "url": url, "pedido_por": pedido_por,
            "em": int(time.time())}
    if len(s.fila) >= 50:
        raise ValueError("FILA CHEIA (50). ESPERE TOCAR UM POUCO.")
    s.fila.append(item)
    canal = canal_voz_do_membro(guild_id, user_id)
    aviso = ""
    if canal and "spotify" in canal["nome"].lower():
        if _agendar(_entrar_e_tocar(guild_id, canal["id"])):
            aviso = f"ENTRANDO NA SALA **{canal['nome']}**."
        else:
            aviso = ("PEDIDO NA FILA. O PLAYER LIGA QUANDO O TOKEN DO "
                     "BOT ESTIVER NO RENDER.")
    elif canal:
        aviso = ("⚠️ VOCÊ ESTÁ EM OUTRA SALA. ENTRE NUMA SALA "
                 "**SPOTIFY** PARA O BOT TOCAR LÁ (PEDIDO FICOU NA FILA).")
    else:
        aviso = ("⚠️ ENTRE NUMA SALA DE VOZ **SPOTIFY** E USE `/tocar` "
                 "DE NOVO PARA O BOT ENTRAR (PEDIDO FICOU NA FILA).")
    posicao = len(s.fila) + (1 if s.atual else 0)
    return (f"🎵 **{titulo}**\n{aviso}\n"
            f"POSIÇÃO NA FILA: **{posicao}** · VOLUME **{s.volume}%**\n"
            "VEJA `/fila`.")


def _vc(guild_id):
    if _CLIENT is None:
        return None
    guild = _CLIENT.get_guild(int(guild_id))
    return guild.voice_client if guild else None


def pular(guild_id):
    s = sala(guild_id)
    vc = _vc(guild_id)
    if vc and (vc.is_playing() or vc.is_paused()):
        vc.stop()  # after() chama a proxima da fila
        return "⏭️ PULANDO PARA A PRÓXIMA DA FILA."
    if s.fila:
        s.fila.popleft()
        return "⏭️ TIREI A PRIMEIRA DA FILA."
    return "NADA TOCANDO E FILA VAZIA."


def pausar(guild_id):
    s = sala(guild_id)
    vc = _vc(guild_id)
    if vc and vc.is_playing():
        vc.pause()
        s.pausado = True
        return "⏸️ MÚSICA PAUSADA. `/continuar` PARA VOLTAR."
    return "NADA TOCANDO PARA PAUSAR."


def continuar(guild_id):
    s = sala(guild_id)
    vc = _vc(guild_id)
    if vc and vc.is_paused():
        vc.resume()
        s.pausado = False
        return "▶️ MÚSICA CONTINUANDO."
    return "NADA PAUSADO."


def parar(guild_id, sair=False):
    s = sala(guild_id)
    s.fila.clear()
    s.atual = None
    s.pausado = False
    vc = _vc(guild_id)
    if vc:
        if vc.is_playing() or vc.is_paused():
            vc.stop()
        if sair:
            _agendar(vc.disconnect())
            s.canal_id = None
            return "⏹️ PAREI, LIMPEI A FILA E SAÍ DA SALA SPOTIFY."
    return "⏹️ PAREI E LIMPEI A FILA."


def definir_volume(guild_id, volume):
    try:
        volume = int(volume)
    except (TypeError, ValueError):
        raise ValueError("VOLUME DE 0 A 100.")
    if not 0 <= volume <= 100:
        raise ValueError("VOLUME DE 0 A 100.")
    s = sala(guild_id)
    s.volume = volume
    # Radio/stream: reaplica na hora reiniciando a fonte atual.
    vc = _vc(guild_id)
    if vc and s.atual and (vc.is_playing() or vc.is_paused()):
        atual = s.atual
        s.fila.appendleft(atual)
        s.atual = None
        vc.stop()
    return f"🔊 VOLUME EM **{volume}%**."
