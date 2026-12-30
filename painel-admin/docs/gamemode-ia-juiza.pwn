// ============================================================
// IA JUIZA BLESS BRASIL - integracao gamemode (exemplo p/ colar)
// Docs completas: painel-admin/docs/ia-juiza.md
//
// O que faz: a cada 60s consulta a fila de sentencas do painel,
// prende o jogador condenado (se online), mostra crime + numero
// do processo + "prova no Discord, copie o numero", aplica a
// multa e marca a sentenca como aplicada no painel.
//
// ANTES DE USAR:
// 1. Troque BLESS_JUIZA_TOKEN pelo token (IA_JUIZA_TOKEN ou
//    BLESS_IA_HUB_TOKEN do Render). Nunca publique esse valor.
// 2. Adapte PrenderJogador()/AplicarMulta() as funcoes reais da
//    sua GM (aqui sao exemplos com SetPlayerPos/Timer/GivePlayerMoney).
// 3. Requer include a_http (padrao do open.mp/SA-MP).
// Sem este codigo na GM, a fila do painel NAO prende ninguem.
// ============================================================
#include <a_samp>
#include <a_http>

#define BLESS_JUIZA_URL   "bless-brasil-painel-admin.onrender.com"
#define BLESS_JUIZA_TOKEN "COLE_O_TOKEN_AQUI" // nunca no APK/chat

forward JuizaConsultarFila();
forward JuizaFilaRecebida(index, response_code, data[]);
forward JuizaSoltar(playerid);

public OnGameModeInit()
{
    SetTimer("JuizaConsultarFila", 60000, true);
    return 1;
}

public JuizaConsultarFila()
{
    // formato=texto: linhas id|nick|pena_min|multa|crime|processo
    new url[256];
    // a_http nao manda header: token vai na query, o que exige
    // IA_JUIZA_TOKEN_QUERY=1 no Render (risco: token em log do
    // servidor; rotacione se vazar). Alternativa mais segura:
    // plugin pawn-requests com header Authorization: Bearer <token>
    // e IA_JUIZA_TOKEN_QUERY desligado.
    format(url, sizeof(url),
        "%s/gamemode/sentencas?formato=texto&token=%s",
        BLESS_JUIZA_URL, BLESS_JUIZA_TOKEN);
    HTTP(0, HTTP_GET, url, "", "JuizaFilaRecebida");
    return 1;
}

stock JuizaBuscarJogador(const nick[])
{
    new nome[MAX_PLAYER_NAME];
    for (new i = 0; i < MAX_PLAYERS; i++)
    {
        if (!IsPlayerConnected(i)) continue;
        GetPlayerName(i, nome, sizeof(nome));
        if (!strcmp(nome, nick, true)) return i;
    }
    return INVALID_PLAYER_ID;
}

// ADAPTAR: troque pelo sistema de prisao real da GM.
stock PrenderJogador(playerid, pena_min, const crime[], const processo[])
{
    SetPlayerPos(playerid, 264.0, 77.0, 1001.0); // cela (exemplo)
    SetPlayerInterior(playerid, 6);
    TogglePlayerControllable(playerid, 0);
    SetTimerEx("JuizaSoltar", pena_min * 60000, false, "i", playerid);
    #pragma unused crime, processo
    return 1;
}

public JuizaSoltar(playerid)
{
    TogglePlayerControllable(playerid, 1);
    SetPlayerInterior(playerid, 0);
    SendClientMessage(playerid, 0x2ECC71FF,
        "Voce cumpriu sua pena e foi solto.");
    return 1;
}

// ADAPTAR: troque pelo sistema de dinheiro real da GM.
stock AplicarMulta(playerid, multa)
{
    GivePlayerMoney(playerid, -multa);
    return 1;
}

public JuizaFilaRecebida(index, response_code, data[])
{
    if (response_code != 200) return 1; // painel fora/token errado
    new pos = 0, linha[256];
    while (JuizaProximaLinha(data, pos, linha, sizeof(linha)))
    {
        new id, nick[25], pena, multa, crime[64], processo[32];
        if (!JuizaParseLinha(linha, id, nick, pena, multa, crime, processo))
            continue;
        new playerid = JuizaBuscarJogador(nick);
        if (playerid == INVALID_PLAYER_ID) continue; // offline: fica na fila
        PrenderJogador(playerid, pena, crime, processo);
        if (multa > 0) AplicarMulta(playerid, multa);
        new msg[256];
        format(msg, sizeof(msg),
            "SENTENCA: %s | Pena: %d min | Multa: R$%d", crime, pena, multa);
        SendClientMessage(playerid, 0xE74C3CFF, msg);
        format(msg, sizeof(msg),
            "Processo: %s (copie este numero)", processo);
        SendClientMessage(playerid, 0xF1C40FFF, msg);
        SendClientMessage(playerid, 0xFFFFFFAA,
            "A prova esta no Discord (canal de julgamentos). "
            "Copie o numero do processo para recorrer com a staff.");
        JuizaMarcarAplicada(id);
    }
    return 1;
}

stock JuizaMarcarAplicada(id)
{
    // POST /gamemode/sentencas/aplicada {"id":id,"token":...}
    // (token no body exige IA_JUIZA_TOKEN_QUERY=1; ver acima).
    new url[256], corpo[192];
    format(url, sizeof(url), "%s/gamemode/sentencas/aplicada",
        BLESS_JUIZA_URL);
    format(corpo, sizeof(corpo), "{\"id\":%d,\"token\":\"%s\"}",
        id, BLESS_JUIZA_TOKEN);
    HTTP(1, HTTP_POST, url, corpo, "JuizaFilaRecebida");
    return 1;
}

stock JuizaProximaLinha(const data[], &pos, linha[], tamanho)
{
    new i = 0;
    if (data[pos] == '\0') return 0;
    while (data[pos] != '\0' && data[pos] != '\n' && i < tamanho - 1)
        linha[i++] = data[pos++];
    linha[i] = '\0';
    if (data[pos] == '\n') pos++;
    return i > 0;
}

stock JuizaParseLinha(const linha[], &id, nick[], &pena, &multa,
                      crime[], processo[])
{
    // id|nick|pena|multa|crime|processo (sscanf se a GM tiver)
    new campos[6][64], c = 0, j = 0;
    for (new i = 0; linha[i] != '\0' && c < 6; i++)
    {
        if (linha[i] == '|') { campos[c][j] = '\0'; c++; j = 0; }
        else if (j < 63) campos[c][j++] = linha[i];
    }
    campos[c][j] = '\0';
    if (c < 5) return 0;
    id = strval(campos[0]);
    format(nick, 25, "%s", campos[1]);
    pena = strval(campos[2]);
    multa = strval(campos[3]);
    format(crime, 64, "%s", campos[4]);
    format(processo, 32, "%s", campos[5]);
    return 1;
}
