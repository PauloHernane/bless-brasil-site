/* Patroa Bless Brasil — atendente online do site oficial.
   Aprovada pelo Paulo em 2026-12-30. Respostas por regras, sem IA paga,
   sem backend e sem coleta de dados. Nunca pede senha ou código. */
(function () {
  "use strict";
  if (window.__bbrPatroa) return;
  window.__bbrPatroa = true;

  var LINKS = {
    apk: "https://github.com/PauloHernane/bless-brasil-site/releases/download/1.4.4/APK.Bless.Brasil.apk",
    principal: "https://discord.gg/EM4hHKfAe4",
    orgs: "https://discord.gg/rpzwZPaWtH",
    tickets: "https://discord.gg/ZZUC75bn5V",
    conta: "conta.html",
    site: "index.html"
  };
  var QUICK = ["⬇️ Baixar APK", "🎮 Como entrar", "💬 Discords", "💜 Doações",
               "🏛️ Organizações", "📜 Regras", "🆘 Suporte"];
  var RULES = [
    { keys: ["baixar", "download", "apk", "instalar", "android"],
      html: "⬇️ <b>Baixar o APK oficial</b>\nUse somente o link oficial do Bless Brasil:\n<a href=\"" + LINKS.apk + "\" target=\"_blank\" rel=\"noopener\">Baixar APK oficial</a>\nDepois instale, abra o jogo, confira o Servidor Brasília e toque em JOGAR." },
    { keys: ["entrar", "servidor", "jogar", "online", "offline", "ip", "endereco", "conexao", "conectar"],
      html: "🎮 <b>Como entrar</b>\n<b>Servidor Brasília (SA-MP/open.mp):</b> 144.217.64.5:6797\nNo APK, selecione Brasília, deixe baixar os dados da cidade e toque em JOGAR.\n\nNo Bless Brasil RPG, você escolhe ENTRAR ONLINE ou JOGAR OFFLINE. O servidor online oficial aparece na tela quando estiver ligado — ninguém precisa digitar endereço." },
    { keys: ["discord", "discords", "comunidade", "grupo"],
      html: "💬 <b>Discords oficiais</b>\n• <a href=\"" + LINKS.principal + "\" target=\"_blank\" rel=\"noopener\">Principal</a> — comunidade e avisos\n• <a href=\"" + LINKS.orgs + "\" target=\"_blank\" rel=\"noopener\">Organizações</a> — recrutamento\n• <a href=\"" + LINKS.tickets + "\" target=\"_blank\" rel=\"noopener\">Tickets</a> — suporte e denúncias" },
    { keys: ["doacao", "doacoes", "doar", "pix", "diamante", "vip", "comprar", "pagamento"],
      html: "💜 <b>Doações e Pix</b>\nA doação é feita pelo canal oficial no <a href=\"" + LINKS.principal + "\" target=\"_blank\" rel=\"noopener\">Discord Principal</a>, usando somente a chave Pix autorizada pela administração.\nA equipe confere o recebimento antes de confirmar e liberar benefícios. Eu não prometo pagamento, reembolso ou liberação automática." },
    { keys: ["organizacao", "organizacoes", "org", "emprego", "trabalho", "policia", "exercito", "hospital", "mafia"],
      html: "🏛️ <b>Organizações</b>\nSão 19 organizações, incluindo Prefeitura Bless, Polícia Federal Bless, Exército Bless, Hospital Bless, News Bless, Polícia Penal Bless, SMT Bless, Polícia Militar Bless, PMM Bless (Polícia Militar Municipal, distinta da PM), PCDF Bless, PRF Bless, BOPE Bless, Bombeiros Bless, Mecânica Bless e grupos da cidade.\n👑 Líderes setados: Prefeitura Bless — Paulo; Polícia Federal Bless — Naiara_Klug; Exército Brasileiro Bless — Murillo_Russo; Verdes Bless — Sr_dyluxo. São 15 vagas de líder abertas. Novo líder (principalmente de organização comprada) só é setado com mínimo de 10 pessoas entrando com ele. Ordem: Discord → site → jogo.\nPara recrutamento, entre no <a href=\"" + LINKS.orgs + "\" target=\"_blank\" rel=\"noopener\">Discord Organizações</a>." },
    { keys: ["regra", "regras", "ban", "punicao", "denuncia", "prova"],
      html: "📜 <b>Regras básicas</b>\n• Respeite os jogadores e a equipe\n• Não use hack, bug ou conta de outra pessoa\n• Não compartilhe senha ou código\n• Denúncia precisa de prova e ticket\n\nEu não aplico nem prometo punição. A equipe analisa cada caso." },
    { keys: ["suporte", "ajuda", "ticket", "problema", "erro", "bug", "fechando", "nao entra"],
      html: "🆘 <b>Suporte</b>\nAbra um ticket no <a href=\"" + LINKS.tickets + "\" target=\"_blank\" rel=\"noopener\">Discord Tickets</a> e envie:\n• seu nick\n• modelo do celular\n• print ou vídeo do erro\n• o que você tocou antes do problema\n\nNunca envie sua senha." },
    { keys: ["conta", "cadastro", "login", "senha", "parear", "celular novo", "troquei"],
      html: "🔐 <b>Conta do site</b>\nCrie ou acesse em <a href=\"" + LINKS.conta + "\">Minha conta</a>. A senha tem mínimo de 6 caracteres.\nNo APK, use CONECTAR DIRETO COM O SITE. Se trocar de celular, libere o aparelho novo no site.\nNunca compartilhe senha ou código." },
    { keys: ["oi", "ola", "bom dia", "boa tarde", "boa noite", "patroa"],
      html: "👑 Oi! Eu sou a <b>Patroa Bless Brasil</b>.\nPosso ajudar com APK, servidor, Discords, doações, organizações, regras e suporte. Toque num botão rápido ou escreva sua pergunta." }
  ];

  var css = [
    ".bbr-patroa-launcher{position:fixed;right:20px;bottom:20px;z-index:99999;display:flex;align-items:center;gap:11px;border:1px solid #ffffff33;background:linear-gradient(135deg,#4c1d95,#7c3aed);color:#fff;border-radius:999px;padding:10px 16px 10px 10px;box-shadow:0 18px 45px #0009;cursor:pointer;font:inherit;font-weight:800}",
    ".bbr-patroa-avatar{position:relative;width:46px;height:46px;flex:0 0 auto;border-radius:50%;display:grid;place-items:center;background:linear-gradient(145deg,#fbbf24,#f59e0b);font-size:25px}",
    ".bbr-patroa-dot{position:absolute;right:0;bottom:1px;width:14px;height:14px;border:3px solid #4c1d95;border-radius:50%;background:#22c55e;box-shadow:0 0 0 0 #22c55e88;animation:bbr-patroa-pulse 1.8s infinite}",
    "@keyframes bbr-patroa-pulse{70%{box-shadow:0 0 0 9px transparent}100%{box-shadow:0 0 0 0 transparent}}",
    ".bbr-patroa-launcher-text{text-align:left;line-height:1.15}.bbr-patroa-launcher-text small{display:block;color:#bbf7d0;font-weight:700;margin-top:3px}",
    ".bbr-patroa-panel{position:fixed;right:20px;bottom:92px;z-index:99999;width:min(390px,calc(100vw - 24px));height:min(620px,calc(100dvh - 112px));display:none;flex-direction:column;overflow:hidden;border:1px solid #ffffff2b;border-radius:24px;background:#160b26;color:#fff;box-shadow:0 28px 80px #000c;font-family:Inter,system-ui,-apple-system,Segoe UI,Roboto,Arial,sans-serif}",
    ".bbr-patroa-panel.bbr-open{display:flex}",
    ".bbr-patroa-head{display:flex;align-items:center;gap:12px;padding:16px;background:linear-gradient(135deg,#3b0764,#6d28d9);border-bottom:1px solid #ffffff22}",
    ".bbr-patroa-head .bbr-patroa-avatar{width:48px;height:48px}",
    ".bbr-patroa-head h2{font-size:18px;margin:0;color:#fff}",
    ".bbr-patroa-status{color:#bbf7d0;font-size:13px;margin-top:3px}.bbr-patroa-status i{display:inline-block;width:9px;height:9px;border-radius:50%;background:#22c55e;margin-right:6px}",
    ".bbr-patroa-close{margin-left:auto;border:0;background:#ffffff18;color:#fff;width:36px;height:36px;border-radius:50%;font-size:20px;cursor:pointer}",
    ".bbr-patroa-messages{flex:1;overflow:auto;padding:16px;background:radial-gradient(circle at top right,#7c3aed22,transparent 45%),#12081f}",
    ".bbr-patroa-msg{max-width:88%;padding:11px 13px;border-radius:17px;margin:0 0 10px;line-height:1.45;font-size:14.5px;white-space:pre-line;word-wrap:break-word}",
    ".bbr-patroa-msg.bbr-bot{background:#2a1747;border:1px solid #ffffff18;border-bottom-left-radius:5px}",
    ".bbr-patroa-msg.bbr-user{margin-left:auto;background:linear-gradient(135deg,#7c3aed,#9333ea);border-bottom-right-radius:5px}",
    ".bbr-patroa-msg a{color:#fde68a;font-weight:800}",
    ".bbr-patroa-typing{color:#c4b5fd;font-size:13px;padding:0 20px 8px;display:none;background:#12081f}",
    ".bbr-patroa-quick{display:flex;gap:8px;overflow-x:auto;padding:11px 12px 4px;background:#160b26;scrollbar-width:none}.bbr-patroa-quick::-webkit-scrollbar{display:none}",
    ".bbr-patroa-quick button{flex:0 0 auto;border:1px solid #a78bfa66;background:#2a1747;color:#ede9fe;border-radius:999px;padding:8px 11px;cursor:pointer;font:inherit;font-size:13px;font-weight:700}.bbr-patroa-quick button:hover{background:#4c1d95}",
    ".bbr-patroa-form{display:flex;gap:9px;padding:12px;background:#160b26}",
    ".bbr-patroa-form input{flex:1;min-width:0;border:1px solid #ffffff2b;border-radius:999px;background:#0f071c;color:#fff;padding:12px 15px;font:inherit;outline:none}.bbr-patroa-form input:focus{border-color:#fbbf24}",
    ".bbr-patroa-send{border:0;border-radius:50%;width:46px;height:46px;flex:0 0 auto;background:linear-gradient(145deg,#fbbf24,#f59e0b);font-size:19px;cursor:pointer}",
    ".bbr-patroa-foot{padding:0 14px 12px;color:#a78bfa;font-size:11.5px;text-align:center;background:#160b26}",
    "@media(max-width:560px){.bbr-patroa-panel{right:12px;bottom:86px}.bbr-patroa-launcher{right:12px;bottom:14px}}"
  ].join("\n");

  function montar() {
    var style = document.createElement("style");
    style.textContent = css;
    document.head.appendChild(style);

    var launcher = document.createElement("button");
    launcher.className = "bbr-patroa-launcher";
    launcher.setAttribute("aria-label", "Abrir chat com a Patroa Bless Brasil");
    launcher.innerHTML = "<span class=\"bbr-patroa-avatar\">👑<span class=\"bbr-patroa-dot\"></span></span>" +
      "<span class=\"bbr-patroa-launcher-text\">Patroa Bless Brasil<small>● Online • responder agora</small></span>";

    var panel = document.createElement("section");
    panel.className = "bbr-patroa-panel";
    panel.setAttribute("aria-label", "Chat da Patroa Bless Brasil");
    panel.innerHTML =
      "<header class=\"bbr-patroa-head\">" +
        "<div class=\"bbr-patroa-avatar\">👑<span class=\"bbr-patroa-dot\"></span></div>" +
        "<div><h2>Patroa Bless Brasil</h2><div class=\"bbr-patroa-status\"><i></i>Online • atendimento automático</div></div>" +
        "<button class=\"bbr-patroa-close\" aria-label=\"Fechar chat\">×</button>" +
      "</header>" +
      "<div class=\"bbr-patroa-messages\"></div>" +
      "<div class=\"bbr-patroa-typing\">Patroa está digitando…</div>" +
      "<div class=\"bbr-patroa-quick\"></div>" +
      "<form class=\"bbr-patroa-form\">" +
        "<input autocomplete=\"off\" placeholder=\"Pergunte para a Patroa…\">" +
        "<button class=\"bbr-patroa-send\" aria-label=\"Enviar\">➤</button>" +
      "</form>" +
      "<div class=\"bbr-patroa-foot\">Respostas por regras do Bless Brasil. Nunca envie senha ou código.</div>";

    document.body.appendChild(launcher);
    document.body.appendChild(panel);

    var messages = panel.querySelector(".bbr-patroa-messages");
    var typing = panel.querySelector(".bbr-patroa-typing");
    var input = panel.querySelector("input");
    var greeted = false;

    function normalize(s) {
      return s.toLowerCase().normalize("NFD").replace(/[\u0300-\u036f]/g, "");
    }
    function addBot(html) {
      var d = document.createElement("div");
      d.className = "bbr-patroa-msg bbr-bot";
      d.innerHTML = html;
      messages.appendChild(d);
      messages.scrollTop = messages.scrollHeight;
    }
    function addUser(text) {
      var d = document.createElement("div");
      d.className = "bbr-patroa-msg bbr-user";
      d.textContent = text;
      messages.appendChild(d);
      messages.scrollTop = messages.scrollHeight;
    }
    function answer(text) {
      var n = normalize(text);
      var rule = null;
      for (var i = 0; i < RULES.length; i++) {
        if (RULES[i].keys.some(function (k) { return n.indexOf(normalize(k)) !== -1; })) {
          rule = RULES[i];
          break;
        }
      }
      typing.style.display = "block";
      setTimeout(function () {
        typing.style.display = "none";
        addBot(rule ? rule.html :
          "👑 Ainda não tenho essa resposta nas minhas regras.\nTente perguntar sobre <b>APK, servidor, Discord, doações, organizações, regras ou suporte</b>.\nSe for um caso pessoal, abra ticket no <a href=\"" + LINKS.tickets + "\" target=\"_blank\" rel=\"noopener\">Discord Tickets</a>.");
      }, 450);
    }
    function openPanel() {
      panel.classList.add("bbr-open");
      if (!greeted) {
        greeted = true;
        addBot("👑 Oi! Eu sou a <b>Patroa Bless Brasil</b> e estou <b>online</b>.\nComo posso ajudar?");
      }
      setTimeout(function () { input.focus(); }, 80);
    }

    launcher.onclick = openPanel;
    panel.querySelector(".bbr-patroa-close").onclick = function () {
      panel.classList.remove("bbr-open");
    };
    var quick = panel.querySelector(".bbr-patroa-quick");
    QUICK.forEach(function (label) {
      var b = document.createElement("button");
      b.type = "button";
      b.textContent = label;
      b.onclick = function () { addUser(label); answer(label); };
      quick.appendChild(b);
    });
    panel.querySelector(".bbr-patroa-form").onsubmit = function (e) {
      e.preventDefault();
      var text = input.value.trim();
      if (!text) return;
      addUser(text);
      input.value = "";
      answer(text);
    };
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", montar);
  } else {
    montar();
  }
})();
