"""Bless Brasil — gerador seguro de chaves internas pelo Discord.

Regras de segurança:
- somente o ID exato do dono (Paulo) pode usar;
- segredo aparece uma única vez numa resposta efêmera do Discord;
- banco e auditoria guardam somente metadados e impressão digital SHA-256;
- chaves de serviços externos nunca são geradas nem pedidas aqui;
- site estático (GitHub Pages) nunca recebe segredo: segredo fica no backend/Render.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Optional

EPHEMERAL = 64
OWNER_ENV = "BLESS_OWNER_DISCORD_ID"
DEFAULT_DB = Path(os.environ.get("BLESS_CHAVES_DB", "bless_chaves.db"))
DEFAULT_AUDIT = Path(os.environ.get("BLESS_CHAVES_AUDIT", "bless_chaves_auditoria.jsonl"))


@dataclass(frozen=True)
class KeySpec:
    id: str
    env_name: str
    title: str
    destination: str
    purpose: str
    generatable: bool = True
    entropy_bytes: int = 48
    prefix: str = "bbr_"
    external_where: str = ""


CATALOG: dict[str, KeySpec] = {
    "ia_hub": KeySpec(
        "ia_hub", "BLESS_IA_HUB_TOKEN", "IA Hub + IA juíza",
        "Render · bless-brasil-painel-admin · Environment",
        "Autentica o hub de IAs e a IA juíza no painel.",
    ),
    "backup": KeySpec(
        "backup", "BLESS_BACKUP_CHAVE", "Backup criptografado",
        "Render · bless-brasil-painel-admin · Environment",
        "Protege os backups automáticos do painel.",
        entropy_bytes=32,
    ),
    "api_interna": KeySpec(
        "api_interna", "BLESS_INTERNAL_API_KEY", "API interna Bless",
        "Render · bless-brasil-painel-admin · Environment",
        "Autentica chamadas internas entre painel, bots e sistemas Bless.",
    ),
    "webhook": KeySpec(
        "webhook", "BLESS_WEBHOOK_SECRET", "Assinatura de webhooks",
        "Render · bless-brasil-painel-admin · Environment",
        "Assina e confere webhooks internos do Bless Brasil.",
    ),
    "sessao": KeySpec(
        "sessao", "BLESS_SESSION_SECRET", "Sessões do painel/site",
        "Render · bless-brasil-painel-admin · Environment",
        "Assina sessões e tokens temporários do backend.",
    ),
    # Externas: o sistema orienta, mas não inventa nem recebe o valor.
    "optiklink": KeySpec(
        "optiklink", "OPTIKLINK_API_KEY", "OptikLink", "Render · Environment",
        "Controla o servidor Brasília pela API do host.",
        generatable=False,
        external_where="Crie/renove no painel da OptikLink e cole direto no Render.",
    ),
    "discord_bot": KeySpec(
        "discord_bot", "DISCORD_BOT_TOKEN", "Bot do Discord", "Render · Environment",
        "Liga o bot Bless Brasil aos três Discords.",
        generatable=False,
        external_where="Crie/renove no Discord Developer Portal e cole direto no Render.",
    ),
    "github": KeySpec(
        "github", "GITHUB_TOKEN", "GitHub", "Render · Environment",
        "Publicações automáticas no repositório do site, se ativadas.",
        generatable=False,
        external_where="Crie um token restrito no GitHub e cole direto no Render.",
    ),
    "stone": KeySpec(
        "stone", "STONE_SECRET_KEY", "Stone/Pix", "Render · Environment",
        "Pagamentos Pix, se o provedor for ativado.",
        generatable=False,
        external_where="Pegue no painel da Stone e cole direto no Render.",
    ),
}


class KeyAccessDenied(PermissionError):
    pass


class KeyRateLimited(RuntimeError):
    pass


def _fingerprint(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _now() -> int:
    return int(time.time())


class KeyVault:
    """Metadados das chaves; nunca persiste o segredo em texto aberto."""

    def __init__(
        self,
        owner_id: Optional[str] = None,
        db_path: Path | str = DEFAULT_DB,
        audit_path: Path | str = DEFAULT_AUDIT,
        max_per_hour: int = 10,
    ) -> None:
        self.owner_id = str(owner_id or os.environ.get(OWNER_ENV, "")).strip()
        self.db_path = Path(db_path)
        self.audit_path = Path(audit_path)
        self.max_per_hour = max_per_hour
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS bless_chaves (
                    protocol TEXT PRIMARY KEY,
                    key_id TEXT NOT NULL,
                    env_name TEXT NOT NULL,
                    fingerprint TEXT NOT NULL UNIQUE,
                    status TEXT NOT NULL,
                    created_by TEXT NOT NULL,
                    created_at INTEGER NOT NULL,
                    expires_at INTEGER,
                    revoked_at INTEGER
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_bless_chaves_key_status "
                "ON bless_chaves(key_id, status)"
            )

    def require_owner(self, user_id: str | int) -> None:
        # Fail closed: sem ID do dono configurado, ninguém gera chave.
        if not self.owner_id or str(user_id) != self.owner_id:
            raise KeyAccessDenied("Somente o Paulo pode criar ou gerenciar chaves.")

    def _audit(self, event: str, protocol: str, key_id: str, user_id: str) -> None:
        record = {
            "event": event,
            "protocol": protocol,
            "key_id": key_id,
            "user_id": str(user_id),
            "at": _now(),
        }
        self.audit_path.parent.mkdir(parents=True, exist_ok=True)
        with self.audit_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    def _next_protocol(self, conn: sqlite3.Connection) -> str:
        row = conn.execute("SELECT COUNT(*) AS total FROM bless_chaves").fetchone()
        return f"BBR-CHAVE-{int(row['total']) + 1:06d}"

    def _check_rate_limit(self, conn: sqlite3.Connection, user_id: str) -> None:
        since = _now() - 3600
        row = conn.execute(
            "SELECT COUNT(*) AS total FROM bless_chaves WHERE created_by=? AND created_at>=?",
            (str(user_id), since),
        ).fetchone()
        if int(row["total"]) >= self.max_per_hour:
            raise KeyRateLimited("Limite de criação de chaves atingido. Tente mais tarde.")

    def create(self, user_id: str | int, key_id: str, ttl_days: int = 365) -> dict:
        self.require_owner(user_id)
        spec = CATALOG.get(key_id)
        if spec is None:
            raise ValueError("Tipo de chave desconhecido.")
        if not spec.generatable:
            raise ValueError(
                f"{spec.title} é uma chave externa e não pode ser criada pelo Discord. "
                f"{spec.external_where}"
            )
        if ttl_days < 1 or ttl_days > 3650:
            raise ValueError("Validade deve ficar entre 1 e 3650 dias.")

        secret = spec.prefix + secrets.token_urlsafe(spec.entropy_bytes)
        created_at = _now()
        expires_at = created_at + ttl_days * 86400
        with self._connect() as conn:
            self._check_rate_limit(conn, str(user_id))
            # Rotação: metadado antigo é revogado. O valor antigo no Render só
            # deixa de funcionar quando Paulo salva o novo e faz deploy.
            conn.execute(
                "UPDATE bless_chaves SET status='revoked', revoked_at=? "
                "WHERE key_id=? AND status IN ('pending','active')",
                (created_at, key_id),
            )
            protocol = self._next_protocol(conn)
            conn.execute(
                "INSERT INTO bless_chaves VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    protocol, key_id, spec.env_name, _fingerprint(secret), "pending",
                    str(user_id), created_at, expires_at, None,
                ),
            )
        self._audit("created", protocol, key_id, str(user_id))
        return {
            "protocol": protocol,
            "key_id": key_id,
            "env_name": spec.env_name,
            "title": spec.title,
            "destination": spec.destination,
            "purpose": spec.purpose,
            "secret": secret,  # somente para a resposta efêmera imediata
            "created_at": created_at,
            "expires_at": expires_at,
            "status": "pending",
        }

    def mark_active(self, user_id: str | int, protocol: str) -> dict:
        self.require_owner(user_id)
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE bless_chaves SET status='active' WHERE protocol=? AND status='pending'",
                (protocol,),
            )
            if cur.rowcount != 1:
                raise ValueError("Protocolo não encontrado ou chave não está pendente.")
            row = conn.execute(
                "SELECT protocol,key_id,env_name,status,created_at,expires_at "
                "FROM bless_chaves WHERE protocol=?", (protocol,)
            ).fetchone()
        self._audit("activated", protocol, row["key_id"], str(user_id))
        return dict(row)

    def revoke(self, user_id: str | int, protocol: str) -> dict:
        self.require_owner(user_id)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT key_id FROM bless_chaves WHERE protocol=?", (protocol,)
            ).fetchone()
            if row is None:
                raise ValueError("Protocolo não encontrado.")
            conn.execute(
                "UPDATE bless_chaves SET status='revoked', revoked_at=? WHERE protocol=?",
                (_now(), protocol),
            )
        self._audit("revoked", protocol, row["key_id"], str(user_id))
        return {"protocol": protocol, "key_id": row["key_id"], "status": "revoked"}

    def status(self, user_id: str | int) -> list[dict]:
        self.require_owner(user_id)
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT protocol,key_id,env_name,status,created_at,expires_at,revoked_at "
                "FROM bless_chaves ORDER BY created_at DESC, protocol DESC LIMIT 50"
            ).fetchall()
        return [dict(row) for row in rows]

    def verify(self, key_id: str, candidate: str) -> bool:
        """Uso interno do backend; nunca peça para colar a chave no Discord."""
        if not candidate:
            return False
        fp = _fingerprint(candidate)
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT fingerprint,expires_at FROM bless_chaves "
                "WHERE key_id=? AND status IN ('pending','active')", (key_id,)
            ).fetchall()
        now = _now()
        return any(
            hmac.compare_digest(fp, row["fingerprint"])
            and (row["expires_at"] is None or int(row["expires_at"]) > now)
            for row in rows
        )


def catalog_text() -> str:
    lines = ["🔐 **Chaves Bless Brasil — somente Paulo**", ""]
    lines.append("**Posso criar aqui (internas):**")
    for spec in CATALOG.values():
        if spec.generatable:
            lines.append(f"• `{spec.id}` → `{spec.env_name}` — {spec.purpose}")
    lines.append("")
    lines.append("**Externas — crio o roteiro, não o valor:**")
    for spec in CATALOG.values():
        if not spec.generatable:
            lines.append(f"• `{spec.id}` → `{spec.env_name}` — {spec.external_where}")
    lines.append("")
    lines.append("⚠️ Nunca cole uma chave pronta no Discord. Segredo só no Render/backend; o site público não guarda chave.")
    return "\n".join(lines)


def ephemeral(content: str, components: Optional[list] = None) -> dict:
    payload: dict = {"content": content, "flags": EPHEMERAL}
    if components:
        payload["components"] = components
    return payload


def confirmation_payload(key_id: str) -> dict:
    spec = CATALOG[key_id]
    if not spec.generatable:
        return ephemeral(
            f"🔑 **{spec.title}** é externa.\n{spec.external_where}\n"
            f"Nome no Render: `{spec.env_name}`.\nNão cole o valor no Discord."
        )
    return ephemeral(
        f"⚠️ Criar uma nova chave **{spec.title}** (`{spec.env_name}`)?\n"
        "Ela aparece uma única vez, só para você, nesta resposta privada. "
        "A anterior fica marcada como substituída; ela só para de valer depois que você salvar a nova no Render e fizer deploy.",
        components=[{
            "type": 1,
            "components": [
                {"type": 2, "style": 3, "label": "✅ Criar chave", "custom_id": f"bbr_chave:confirm:{key_id}"},
                {"type": 2, "style": 2, "label": "Cancelar", "custom_id": "bbr_chave:cancel"},
            ],
        }],
    )


def created_payload(created: dict) -> dict:
    return ephemeral(
        f"🔐 **Chave criada — copie agora, ela não será mostrada de novo**\n"
        f"Protocolo: `{created['protocol']}`\n"
        f"Variável: `{created['env_name']}`\n"
        f"Destino: {created['destination']}\n\n"
        f"||`{created['secret']}`||\n\n"
        "1. Abra o Render → serviço do painel → **Environment**.\n"
        f"2. Edite/adicione `{created['env_name']}` e cole o valor.\n"
        "3. Toque **Save and deploy** e espere ficar **Live**.\n"
        "4. Volte e toque **Já salvei no Render**.\n\n"
        "Não envie print com a chave visível. Esta resposta deve ser apagada em até 60 segundos pelo bot.",
        components=[{
            "type": 1,
            "components": [
                {"type": 2, "style": 3, "label": "✅ Já salvei no Render",
                 "custom_id": f"bbr_chave:active:{created['protocol']}"},
                {"type": 2, "style": 4, "label": "🗑️ Apagar agora",
                 "custom_id": "bbr_chave:delete"},
            ],
        }],
    )


class DiscordKeyCommands:
    """Adaptador sem dependência para interactions do Discord.

    O chamador deve responder com o payload retornado e, quando houver
    `delete_after_seconds`, apagar a resposta original nesse prazo.
    """

    def __init__(self, vault: KeyVault) -> None:
        self.vault = vault

    def handle_command(self, user_id: str | int, action: str, key_id: str = "") -> dict:
        try:
            self.vault.require_owner(user_id)
            if action in {"ajuda", "listar", "externas"}:
                return ephemeral(catalog_text())
            if action in {"criar", "rotacionar"}:
                if key_id not in CATALOG:
                    return ephemeral("Escolha um tipo válido. Use `/chave listar`.")
                return confirmation_payload(key_id)
            if action == "status":
                rows = self.vault.status(user_id)
                if not rows:
                    return ephemeral("Nenhuma chave interna criada ainda.")
                lines = ["🔐 **Últimas chaves (sem valores)**"]
                for row in rows[:20]:
                    lines.append(
                        f"• `{row['protocol']}` · `{row['env_name']}` · **{row['status']}**"
                    )
                return ephemeral("\n".join(lines))
            return ephemeral("Use `/chave ajuda`.")
        except (KeyAccessDenied, KeyRateLimited, ValueError) as exc:
            return ephemeral(f"⛔ {exc}")

    def handle_button(self, user_id: str | int, custom_id: str) -> dict:
        try:
            self.vault.require_owner(user_id)
            parts = custom_id.split(":")
            if parts[:2] == ["bbr_chave", "cancel"]:
                return ephemeral("Cancelado. Nenhuma chave foi criada.")
            if parts[:2] == ["bbr_chave", "delete"]:
                return {"content": "Apagando esta resposta privada.", "flags": EPHEMERAL,
                        "delete_after_seconds": 0}
            if len(parts) == 3 and parts[:2] == ["bbr_chave", "confirm"]:
                created = self.vault.create(user_id, parts[2])
                payload = created_payload(created)
                payload["delete_after_seconds"] = 60
                return payload
            if len(parts) == 3 and parts[:2] == ["bbr_chave", "active"]:
                row = self.vault.mark_active(user_id, parts[2])
                return ephemeral(
                    f"✅ `{row['protocol']}` marcada como ativa para `{row['env_name']}`. "
                    "Confira o health do painel para confirmar que o Render reconheceu."
                )
            return ephemeral("Botão desconhecido ou expirado.")
        except (KeyAccessDenied, KeyRateLimited, ValueError) as exc:
            return ephemeral(f"⛔ {exc}")


SLASH_COMMAND = {
    "name": "chave",
    "description": "Criar e gerenciar chaves internas Bless (somente Paulo)",
    "default_member_permissions": "8",  # Administrator; a trava real é o ID do dono
    "dm_permission": False,
    "options": [
        {
            "type": 3, "name": "acao", "description": "O que fazer", "required": True,
            "choices": [
                {"name": "ajuda", "value": "ajuda"},
                {"name": "listar", "value": "listar"},
                {"name": "criar", "value": "criar"},
                {"name": "rotacionar", "value": "rotacionar"},
                {"name": "status", "value": "status"},
                {"name": "externas", "value": "externas"},
            ],
        },
        {
            "type": 3, "name": "tipo", "description": "Tipo da chave", "required": False,
            "choices": [
                {"name": f"{spec.title} ({spec.env_name})", "value": spec.id}
                for spec in CATALOG.values()
            ],
        },
    ],
}
