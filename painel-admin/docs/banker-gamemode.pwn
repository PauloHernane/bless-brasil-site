// ============================================================
// BANKER BLESS BRASIL - banco do jogador DENTRO do jogo
// Docs/instalacao: painel-admin/docs/banker.md
//
// NPC bancario (actor) + caixa eletronico (pickup) + dialogs e
// comandos: /banco (menu), /saldo, /depositar, /sacar,
// /transferir, /extrato, /emprestimo, /pagaremprestimo.
// O cofre/fila fica no painel (backend/banker.py); dinheiro na
// mao so este codigo mexe, e so depois do OK do painel:
//  - deposito: painel registra PENDENTE, GM debita a mao e
//    confirma; painel credita a conta uma unica vez.
//  - saque: painel debita/reserva a conta, GM entrega na mao e
//    confirma; se falhar, confirma "falhou" e o painel estorna.
//  - transferencia/emprestimo: aplicados na conta pelo painel.
// Protocolo de tudo: BBR-BAN-XXXXXX. APK so espelha saldo/extrato.
//
// ANTES DE USAR (passo a passo no banker.md):
// 1. Troque BLESS_BANKER_TOKEN pelo token do Render (BANKER_TOKEN
//    ou IA_JUIZA_TOKEN). Nunca publique, nunca ponha no APK.
// 2. Troque as coordenadas do NPC/caixa pelas do banco da cidade.
// 3. Confira se os dialogids 24100+ nao colidem com a GM.
// 4. Adapte BlessBanker_DinheiroMao/Dar/Tirar se a GM usa variavel
//    propria de dinheiro (anti-cheat) em vez de GivePlayerMoney.
// 5. Chame os hooks nos callbacks que a GM ja tem (ver banker.md),
//    ou defina BLESS_BANKER_CALLBACKS_PROPRIOS se a GM nao tiver
//    OnGameModeInit/OnPlayerConnect/OnDialogResponse/
//    OnPlayerCommandText/OnPlayerPickUpPickup proprios.
// Sem este codigo colado e compilado na GM, NAO existe banco
// dentro do jogo: o painel so guarda a fila.
// ============================================================
#include <a_samp>
#include <a_http>

#define BLESS_BANKER_HOST  "bless-brasil-painel-admin.onrender.com"
#define BLESS_BANKER_TOKEN "COLE_O_TOKEN_AQUI" // nunca no APK/chat
#define BLESS_BANKER_SERVIDOR "brasilia"

// TROCAR: posicao real do banco na cidade (exemplo: rua, mundo 0).
#define BLESS_BANKER_NPC_X 1462.0
#define BLESS_BANKER_NPC_Y -1010.0
#define BLESS_BANKER_NPC_Z 26.8
#define BLESS_BANKER_NPC_A 180.0
#define BLESS_BANKER_NPC_SKIN 211 // bancario
#define BLESS_BANKER_CAIXA_X 1465.0
#define BLESS_BANKER_CAIXA_Y -1010.0
#define BLESS_BANKER_CAIXA_Z 26.8
#define BLESS_BANKER_INTERIOR 0
#define BLESS_BANKER_MUNDO 0
#define BLESS_BANKER_RAIO 3.0

#define BLESS_BANKER_DIALOG_MENU        24100
#define BLESS_BANKER_DIALOG_DEPOSITAR   24101
#define BLESS_BANKER_DIALOG_SACAR       24102
#define BLESS_BANKER_DIALOG_TRANSF_NICK 24103
#define BLESS_BANKER_DIALOG_TRANSF_VALOR 24104
#define BLESS_BANKER_DIALOG_EMPRESTIMO  24105
#define BLESS_BANKER_DIALOG_PAGAR       24106
#define BLESS_BANKER_DIALOG_INFO        24107

#define BLESS_BANKER_COOLDOWN_MS 3000
#define BLESS_BANKER_VALOR_MAX 500000 // espelha BANKER_LIMITE_OPERACAO

// Estado por jogador: 1 operacao por vez (anti-duplicidade).
new gBankerOcupado[MAX_PLAYERS];
new gBankerUltimaOp[MAX_PLAYERS];
new gBankerPendenteTipo[MAX_PLAYERS][24];   // deposito/saque/...
new gBankerPendenteValor[MAX_PLAYERS];
new gBankerPendenteProtocolo[MAX_PLAYERS][16];
new gBankerPendenteEntregue[MAX_PLAYERS];   // mao ja mexeu?
new gBankerDestino[MAX_PLAYERS][MAX_PLAYER_NAME];
new gBankerCaixaPickup = -1;

forward BlessBanker_AbrirMenu(playerid);
forward BlessBanker_PedirValor(playerid, dialogid, const titulo[],
                             const texto[]);
forward BlessBanker_Consultar(playerid, const rota[]);
forward BlessBanker_Resposta(index, response_code, data[]);
forward BlessBanker_ConfirmarResposta(index, response_code, data[]);
forward BlessBanker_RetryConfirm(playerid);
forward BlessBanker_PendentesResposta(index, response_code, data[]);

// ---------- dinheiro na mao: ADAPTAR a GM ----------
// Se a GM guarda dinheiro em variavel (ex.: PlayerInfo[playerid][pCash]),
// troque o corpo destas 3 funcoes. Nao misture os dois sistemas.
stock BlessBanker_DinheiroMao(playerid) { return GetPlayerMoney(playerid); }
stock BlessBanker_DarDinheiroMao(playerid, valor)
{ GivePlayerMoney(playerid, valor); return 1; }
stock BlessBanker_TirarDinheiroMao(playerid, valor)
{ GivePlayerMoney(playerid, -valor); return 1; }

stock BlessBanker_Nick(playerid, nick[], tamanho)
{
    GetPlayerName(playerid, nick, tamanho);
    return 1;
}

stock BlessBanker_PertoDoBanco(playerid)
{
    if (GetPlayerInterior(playerid) != BLESS_BANKER_INTERIOR) return 0;
    if (GetPlayerVirtualWorld(playerid) != BLESS_BANKER_MUNDO) return 0;
    return IsPlayerInRangeOfPoint(playerid, BLESS_BANKER_RAIO,
               BLESS_BANKER_NPC_X, BLESS_BANKER_NPC_Y, BLESS_BANKER_NPC_Z)
        || IsPlayerInRangeOfPoint(playerid, BLESS_BANKER_RAIO,
               BLESS_BANKER_CAIXA_X, BLESS_BANKER_CAIXA_Y,
               BLESS_BANKER_CAIXA_Z);
}

stock BlessBanker_Msg(playerid, const texto[])
{
    SendClientMessage(playerid, 0x2ECC71FF, texto);
    return 1;
}

stock BlessBanker_Erro(playerid, const texto[])
{
    SendClientMessage(playerid, 0xE74C3CFF, texto);
    return 1;
}

// ---------- instalacao no mundo ----------
stock BlessBanker_OnGameModeInit()
{
    new actor = CreateActor(BLESS_BANKER_NPC_SKIN, BLESS_BANKER_NPC_X,
        BLESS_BANKER_NPC_Y, BLESS_BANKER_NPC_Z, BLESS_BANKER_NPC_A);
    if (actor != INVALID_ACTOR_ID)
    {
        SetActorVirtualWorld(actor, BLESS_BANKER_MUNDO);
        SetActorInvulnerable(actor, true);
    }
    Create3DTextLabel("BANCO BLESS BRASIL\nDigite /banco",
        0x2ECC71FF, BLESS_BANKER_NPC_X, BLESS_BANKER_NPC_Y,
        BLESS_BANKER_NPC_Z + 1.0, 15.0, BLESS_BANKER_MUNDO, 0);
    // 1274 = icone de dinheiro; troque pelo modelo do caixa da cidade.
    gBankerCaixaPickup = CreatePickup(1274, 1, BLESS_BANKER_CAIXA_X,
        BLESS_BANKER_CAIXA_Y, BLESS_BANKER_CAIXA_Z, BLESS_BANKER_MUNDO);
    Create3DTextLabel("CAIXA ELETRONICO\nDigite /banco", 0xF1C40FFF,
        BLESS_BANKER_CAIXA_X, BLESS_BANKER_CAIXA_Y,
        BLESS_BANKER_CAIXA_Z + 1.0, 15.0, BLESS_BANKER_MUNDO, 0);
    // Fila: a cada 5 min confere pendentes (so log; quem resolve
    // saque pendente e a staff, p/ nunca entregar duas vezes).
    SetTimer("BlessBanker_ConsultarPendentes", 300000, true);
    return 1;
}

forward BlessBanker_ConsultarPendentes();
public BlessBanker_ConsultarPendentes()
{
    new url[192], corpo[256];
    format(url, sizeof(url), "%s/gamemode/banker/pendentes",
        BLESS_BANKER_HOST);
    format(corpo, sizeof(corpo),
        "{\"servidor\":\"%s\",\"formato\":\"texto\",\"token\":\"%s\"}",
        BLESS_BANKER_SERVIDOR, BLESS_BANKER_TOKEN);
    HTTP(9901, HTTP_POST, url, corpo, "BlessBanker_PendentesResposta");
    return 1;
}

public BlessBanker_PendentesResposta(index, response_code, data[])
{
    #pragma unused index
    if (response_code == 200 && strlen(data) > 0)
        printf("[banker] operacoes pendentes do jogo:\n%s", data);
    return 1;
}

stock BlessBanker_OnPlayerConnect(playerid)
{
    gBankerOcupado[playerid] = 0;
    gBankerUltimaOp[playerid] = 0;
    gBankerPendenteEntregue[playerid] = 0;
    gBankerPendenteProtocolo[playerid][0] = '\0';
    return 1;
}

stock BlessBanker_OnPlayerPickUpPickup(playerid, pickupid)
{
    if (pickupid == gBankerCaixaPickup)
    {
        BlessBanker_AbrirMenu(playerid);
        return 1;
    }
    return 0;
}

// ---------- menu/dialogs ----------
stock BlessBanker_AbrirMenu(playerid)
{
    if (!BlessBanker_PertoDoBanco(playerid))
        return BlessBanker_Erro(playerid,
            "Va ate o NPC ou o caixa do Banco Bless Brasil.");
    ShowPlayerDialog(playerid, BLESS_BANKER_DIALOG_MENU,
        DIALOG_STYLE_LIST, "BANCO BLESS BRASIL",
        "Saldo\nDepositar\nSacar\nTransferir\nExtrato\n"
        "Emprestimo\nPagar emprestimo",
        "Escolher", "Fechar");
    return 1;
}

stock BlessBanker_PedirValor(playerid, dialogid, const titulo[],
                             const texto[])
{
    ShowPlayerDialog(playerid, dialogid, DIALOG_STYLE_INPUT, titulo,
        texto, "Confirmar", "Voltar");
    return 1;
}

stock BlessBanker_ValorValido(const texto[], &valor)
{
    valor = strval(texto);
    if (valor <= 0 || valor > BLESS_BANKER_VALOR_MAX) return 0;
    for (new i = 0; texto[i] != '\0'; i++)
        if (texto[i] < '0' || texto[i] > '9') return 0;
    return 1;
}

// ---------- HTTP p/ o painel (formato texto, token no body) ----------
// a_http nao manda header: exige BANKER_TOKEN_BODY=1 (ou
// IA_JUIZA_TOKEN_QUERY=1) no Render. Alternativa segura: plugin
// pawn-requests com Authorization: Bearer e token fora do body.
// a_http antigo pode nao fazer TLS: se o host so aceita HTTPS e a
// resposta nao chega, use pawn-requests (ver banker.md).
stock BlessBanker_Post(playerid, const rota[], const corpo[],
                       const callback[])
{
    new url[224];
    format(url, sizeof(url), "%s%s", BLESS_BANKER_HOST, rota);
    HTTP(playerid, HTTP_POST, url, corpo, callback);
    return 1;
}

stock BlessBanker_IniciarOp(playerid, const tipo[], valor,
                            const destino[])
{
    if (gBankerOcupado[playerid])
        return BlessBanker_Erro(playerid,
            "Aguarde a operacao anterior terminar.");
    if (GetTickCount() - gBankerUltimaOp[playerid]
            < BLESS_BANKER_COOLDOWN_MS)
        return BlessBanker_Erro(playerid, "Aguarde alguns segundos.");
    if (!BlessBanker_PertoDoBanco(playerid))
        return BlessBanker_Erro(playerid,
            "Operacao so no NPC/caixa do banco.");
    if (!strcmp(tipo, "deposito")
            && BlessBanker_DinheiroMao(playerid) < valor)
        return BlessBanker_Erro(playerid,
            "Voce nao tem esse dinheiro na mao.");
    new nick[MAX_PLAYER_NAME], chave[96], corpo[512];
    BlessBanker_Nick(playerid, nick, sizeof(nick));
    // Idempotencia: repetir o mesmo clique nao debita duas vezes.
    format(chave, sizeof(chave), "%s-%d-%d", nick, GetTickCount(),
        random(999999));
    format(gBankerPendenteTipo[playerid], 24, "%s", tipo);
    gBankerPendenteValor[playerid] = valor;
    gBankerPendenteEntregue[playerid] = 0;
    gBankerPendenteProtocolo[playerid][0] = '\0';
    gBankerOcupado[playerid] = 1;
    gBankerUltimaOp[playerid] = GetTickCount();
    TogglePlayerControllable(playerid, 0); // nao gastar no meio
    format(corpo, sizeof(corpo),
        "{\"tipo\":\"%s\",\"nick\":\"%s\",\"destino\":\"%s\","
        "\"valor\":%d,\"moeda\":\"dinheiro\",\"servidor\":\"%s\","
        "\"idempotency_key\":\"%s\",\"formato\":\"texto\","
        "\"token\":\"%s\"}",
        tipo, nick, destino, valor, BLESS_BANKER_SERVIDOR, chave,
        BLESS_BANKER_TOKEN);
    BlessBanker_Post(playerid, "/gamemode/banker/operacao", corpo,
        "BlessBanker_Resposta");
    BlessBanker_Msg(playerid, "Banco: processando...");
    return 1;
}

stock BlessBanker_Consultar(playerid, const rota[])
{
    new nick[MAX_PLAYER_NAME], corpo[384];
    BlessBanker_Nick(playerid, nick, sizeof(nick));
    format(gBankerPendenteTipo[playerid], 24, "consulta");
    format(corpo, sizeof(corpo),
        "{\"nick\":\"%s\",\"servidor\":\"%s\",\"formato\":\"texto\","
        "\"token\":\"%s\"}", nick, BLESS_BANKER_SERVIDOR,
        BLESS_BANKER_TOKEN);
    BlessBanker_Post(playerid, rota, corpo, "BlessBanker_Resposta");
    return 1;
}

stock BlessBanker_Confirmar(playerid, const resultado[])
{
    new corpo[384];
    format(corpo, sizeof(corpo),
        "{\"protocolo\":\"%s\",\"resultado\":\"%s\","
        "\"formato\":\"texto\",\"token\":\"%s\"}",
        gBankerPendenteProtocolo[playerid], resultado,
        BLESS_BANKER_TOKEN);
    BlessBanker_Post(playerid, "/gamemode/banker/confirmar", corpo,
        "BlessBanker_ConfirmarResposta");
    return 1;
}

public BlessBanker_RetryConfirm(playerid)
{
    // Dinheiro na mao ja mexeu: so reconfirma, nunca mexe de novo.
    if (IsPlayerConnected(playerid)
            && gBankerPendenteProtocolo[playerid][0] != '\0')
        BlessBanker_Confirmar(playerid, "aplicado");
    return 1;
}

stock BlessBanker_Liberar(playerid)
{
    gBankerOcupado[playerid] = 0;
    gBankerPendenteProtocolo[playerid][0] = '\0';
    if (IsPlayerConnected(playerid))
        TogglePlayerControllable(playerid, 1);
    return 1;
}

// Parse "OK|protocolo|status|dinheiro|diamantes|valor|taxa|tipo"
// ou "OK|SALDO|dinheiro|diamantes|emprestimo_restante|nick".
stock BlessBanker_Campo(const data[], indice, campo[], tamanho)
{
    new atual = 0, j = 0;
    campo[0] = '\0';
    for (new i = 0; data[i] != '\0' && data[i] != '\n'; i++)
    {
        if (data[i] == '|')
        {
            if (atual == indice) { campo[j] = '\0'; return 1; }
            atual++; j = 0;
        }
        else if (atual == indice && j < tamanho - 1)
            campo[j++] = data[i];
    }
    campo[j] = '\0';
    return atual == indice;
}

public BlessBanker_Resposta(index, response_code, data[])
{
    new playerid = index;
    if (!IsPlayerConnected(playerid)) return 1;
    new campo[64], msg[192];
    if (response_code != 200
            || !BlessBanker_Campo(data, 0, campo, sizeof(campo))
            || strcmp(campo, "OK"))
    {
        BlessBanker_Campo(data, 1, campo, sizeof(campo));
        if (campo[0] == '\0')
            format(campo, sizeof(campo),
                "painel fora do ar, tente depois");
        format(msg, sizeof(msg), "Banco recusou: %s", campo);
        BlessBanker_Erro(playerid, msg);
        BlessBanker_Liberar(playerid);
        return 1;
    }
    if (!strcmp(gBankerPendenteTipo[playerid], "consulta"))
    {
        // Saldo/extrato: mostra como veio (linhas EXT|...).
        ShowPlayerDialog(playerid, BLESS_BANKER_DIALOG_INFO,
            DIALOG_STYLE_MSGBOX, "BANCO BLESS BRASIL", data,
            "Fechar", "");
        return 1;
    }
    new protocolo[16], status[24], dinheiro[24];
    BlessBanker_Campo(data, 1, protocolo, sizeof(protocolo));
    BlessBanker_Campo(data, 2, status, sizeof(status));
    BlessBanker_Campo(data, 3, dinheiro, sizeof(dinheiro));
    format(gBankerPendenteProtocolo[playerid], 16, "%s", protocolo);
    if (!strcmp(status, "PENDENTE_JOGO")
            && !gBankerPendenteEntregue[playerid])
    {
        // Agora sim mexe na mao, uma unica vez, e confirma.
        if (!strcmp(gBankerPendenteTipo[playerid], "deposito"))
        {
            if (BlessBanker_DinheiroMao(playerid)
                    < gBankerPendenteValor[playerid])
            {
                BlessBanker_Confirmar(playerid, "falhou");
                BlessBanker_Erro(playerid,
                    "Deposito cancelado: dinheiro na mao insuficiente.");
                return 1;
            }
            BlessBanker_TirarDinheiroMao(playerid,
                gBankerPendenteValor[playerid]);
        }
        else if (!strcmp(gBankerPendenteTipo[playerid], "saque"))
        {
            BlessBanker_DarDinheiroMao(playerid,
                gBankerPendenteValor[playerid]);
        }
        gBankerPendenteEntregue[playerid] = 1;
        BlessBanker_Confirmar(playerid, "aplicado");
        return 1;
    }
    format(msg, sizeof(msg),
        "Banco OK. Protocolo %s | Saldo na conta: R$%s",
        protocolo, dinheiro);
    BlessBanker_Msg(playerid, msg);
    BlessBanker_Liberar(playerid);
    return 1;
}

public BlessBanker_ConfirmarResposta(index, response_code, data[])
{
    new playerid = index;
    if (!IsPlayerConnected(playerid)) return 1;
    new campo[64], msg[192];
    if (response_code != 200
            || !BlessBanker_Campo(data, 0, campo, sizeof(campo))
            || strcmp(campo, "OK"))
    {
        // Nao mexe na mao de novo: reconfirma em 30s e avisa o
        // protocolo p/ staff resolver se persistir.
        format(msg, sizeof(msg),
            "Banco: confirmacao pendente do protocolo %s. "
            "Guarde esse numero.", gBankerPendenteProtocolo[playerid]);
        BlessBanker_Erro(playerid, msg);
        SetTimerEx("BlessBanker_RetryConfirm", 30000, false, "i",
            playerid);
        gBankerOcupado[playerid] = 0;
        TogglePlayerControllable(playerid, 1);
        return 1;
    }
    new dinheiro[24];
    BlessBanker_Campo(data, 3, dinheiro, sizeof(dinheiro));
    format(msg, sizeof(msg),
        "Banco OK. Protocolo %s | Saldo na conta: R$%s",
        gBankerPendenteProtocolo[playerid], dinheiro);
    BlessBanker_Msg(playerid, msg);
    BlessBanker_Liberar(playerid);
    return 1;
}

// ---------- dialogs ----------
stock BlessBanker_OnDialogResponse(playerid, dialogid, response,
                                   listitem, inputtext[])
{
    new valor;
    if (dialogid == BLESS_BANKER_DIALOG_MENU)
    {
        if (!response) return 1;
        switch (listitem)
        {
            case 0: BlessBanker_Consultar(playerid,
                        "/gamemode/banker/saldo");
            case 1: BlessBanker_PedirValor(playerid,
                        BLESS_BANKER_DIALOG_DEPOSITAR, "DEPOSITAR",
                        "Valor para depositar (dinheiro na mao):");
            case 2: BlessBanker_PedirValor(playerid,
                        BLESS_BANKER_DIALOG_SACAR, "SACAR",
                        "Valor para sacar da conta:");
            case 3: ShowPlayerDialog(playerid,
                        BLESS_BANKER_DIALOG_TRANSF_NICK,
                        DIALOG_STYLE_INPUT, "TRANSFERIR",
                        "Nick exato de quem recebe:",
                        "Continuar", "Voltar");
            case 4: BlessBanker_Consultar(playerid,
                        "/gamemode/banker/extrato");
            case 5: BlessBanker_PedirValor(playerid,
                        BLESS_BANKER_DIALOG_EMPRESTIMO, "EMPRESTIMO",
                        "Valor do emprestimo (juros e prazo no "
                        "extrato; 1 ativo por vez):");
            case 6: BlessBanker_PedirValor(playerid,
                        BLESS_BANKER_DIALOG_PAGAR, "PAGAR EMPRESTIMO",
                        "Valor do pagamento (debita da conta):");
        }
        return 1;
    }
    if (!response) return 1;
    if (dialogid == BLESS_BANKER_DIALOG_TRANSF_NICK)
    {
        if (strlen(inputtext) < 3)
            return BlessBanker_Erro(playerid, "Nick invalido.");
        format(gBankerDestino[playerid], MAX_PLAYER_NAME, "%s",
            inputtext);
        BlessBanker_PedirValor(playerid,
            BLESS_BANKER_DIALOG_TRANSF_VALOR, "TRANSFERIR",
            "Valor da transferencia (taxa do banco inclusa no "
            "debito):");
        return 1;
    }
    if (dialogid >= BLESS_BANKER_DIALOG_DEPOSITAR
            && dialogid <= BLESS_BANKER_DIALOG_PAGAR)
    {
        if (!BlessBanker_ValorValido(inputtext, valor))
            return BlessBanker_Erro(playerid,
                "Valor invalido (inteiro, dentro do limite).");
        if (dialogid == BLESS_BANKER_DIALOG_DEPOSITAR)
            BlessBanker_IniciarOp(playerid, "deposito", valor, "");
        else if (dialogid == BLESS_BANKER_DIALOG_SACAR)
            BlessBanker_IniciarOp(playerid, "saque", valor, "");
        else if (dialogid == BLESS_BANKER_DIALOG_TRANSF_VALOR)
            BlessBanker_IniciarOp(playerid, "transferencia", valor,
                gBankerDestino[playerid]);
        else if (dialogid == BLESS_BANKER_DIALOG_EMPRESTIMO)
            BlessBanker_IniciarOp(playerid, "emprestimo", valor, "");
        else if (dialogid == BLESS_BANKER_DIALOG_PAGAR)
            BlessBanker_IniciarOp(playerid, "pagamento_emprestimo",
                valor, "");
        return 1;
    }
    return 0;
}

// ---------- comandos ----------
stock BlessBanker_OnPlayerCommandText(playerid, cmdtext[])
{
    if (!strcmp(cmdtext, "/banco", true))
    { BlessBanker_AbrirMenu(playerid); return 1; }
    if (!strcmp(cmdtext, "/saldo", true))
    { BlessBanker_Consultar(playerid, "/gamemode/banker/saldo");
      return 1; }
    if (!strcmp(cmdtext, "/extrato", true))
    { BlessBanker_Consultar(playerid, "/gamemode/banker/extrato");
      return 1; }
    if (!strcmp(cmdtext, "/depositar", true))
    { BlessBanker_PedirValor(playerid, BLESS_BANKER_DIALOG_DEPOSITAR,
        "DEPOSITAR", "Valor para depositar (dinheiro na mao):");
      return 1; }
    if (!strcmp(cmdtext, "/sacar", true))
    { BlessBanker_PedirValor(playerid, BLESS_BANKER_DIALOG_SACAR,
        "SACAR", "Valor para sacar da conta:"); return 1; }
    if (!strcmp(cmdtext, "/transferir", true))
    { ShowPlayerDialog(playerid, BLESS_BANKER_DIALOG_TRANSF_NICK,
        DIALOG_STYLE_INPUT, "TRANSFERIR",
        "Nick exato de quem recebe:", "Continuar", "Voltar");
      return 1; }
    if (!strcmp(cmdtext, "/emprestimo", true))
    { BlessBanker_PedirValor(playerid, BLESS_BANKER_DIALOG_EMPRESTIMO,
        "EMPRESTIMO", "Valor do emprestimo:"); return 1; }
    if (!strcmp(cmdtext, "/pagaremprestimo", true))
    { BlessBanker_PedirValor(playerid, BLESS_BANKER_DIALOG_PAGAR,
        "PAGAR EMPRESTIMO", "Valor do pagamento:"); return 1; }
    return 0;
}

#if defined BLESS_BANKER_CALLBACKS_PROPRIOS
// So defina isto se a GM NAO tiver estes callbacks; senao chame os
// hooks BlessBanker_On* dentro dos callbacks existentes.
public OnGameModeInit() { BlessBanker_OnGameModeInit(); return 1; }
public OnPlayerConnect(playerid)
{ BlessBanker_OnPlayerConnect(playerid); return 1; }
public OnPlayerPickUpPickup(playerid, pickupid)
{ return BlessBanker_OnPlayerPickUpPickup(playerid, pickupid); }
public OnDialogResponse(playerid, dialogid, response, listitem,
                        inputtext[])
{
    return BlessBanker_OnDialogResponse(playerid, dialogid, response,
        listitem, inputtext);
}
public OnPlayerCommandText(playerid, cmdtext[])
{ return BlessBanker_OnPlayerCommandText(playerid, cmdtext); }
#endif
