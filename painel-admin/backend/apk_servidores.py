#!/usr/bin/env python3
"""Lista de servidores no APK Bless Brasil (5 espacos).
Brasilia liberado, Rio de Janeiro so administracao (nick), 3 espacos fechados.
GET /apk/servidores/pagina -> HTML para o WebView do APK.
GET /apk/servidores/admin?nick=X -> {"admin": true/false}
Nicks da administracao: env APK_ADMINS_NICKS (separados por virgula).
"""
import os

SERVIDORES = [
    {"nome": "Bless Brasil — Brasília", "ip": "144.217.64.5", "porta": 6797,
     "acesso": "todos"},
    {"nome": "Bless Brasil — Rio de Janeiro", "ip": "51.38.205.167", "porta": 18121,
     "acesso": "administracao"},
    {"nome": "", "ip": "", "porta": 0, "acesso": "fechado"},
    {"nome": "", "ip": "", "porta": 0, "acesso": "fechado"},
    {"nome": "", "ip": "", "porta": 0, "acesso": "fechado"},
]


def _admins():
    bruto = os.environ.get("APK_ADMINS_NICKS", "Dg_Games")
    return {n.strip().lower() for n in bruto.split(",") if n.strip()}


def eh_admin(nick):
    return str(nick or "").strip().lower() in _admins()


PAGINA = """<!doctype html><html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Servidores Bless Brasil</title><style>
body{margin:0;font-family:sans-serif;background:#150a2e;color:#fff;padding:16px}
h1{font-size:20px;color:#ffd23f}
.srv{margin:12px 0;padding:16px;border-radius:14px;background:#2a1650}
.srv b{font-size:17px}.srv small{color:#cbb8ff}
.fechado{opacity:.45}
button{margin-top:10px;padding:12px 20px;border:0;border-radius:10px;
background:#ffd23f;font-weight:bold;font-size:15px}
input{width:100%;box-sizing:border-box;padding:12px;border-radius:10px;border:0;
font-size:16px;margin:8px 0}
</style></head><body><h1>👑 Servidores Bless Brasil</h1>
<input id="nick" placeholder="Seu nick no jogo (ex.: Nome_Sobrenome)">
<div id="lista"></div>
<script>
const servidores=__SERVIDORES__;
function desenhar(admin){
 const lista=document.getElementById('lista');lista.innerHTML='';
 servidores.forEach(function(s,i){
  const div=document.createElement('div');
  let estado='',botao='';
  if(s.acesso==='fechado'){div.className='srv fechado';
   div.innerHTML='<b>🔒 Espaço fechado</b><br><small>Em breve</small>';}
  else if(s.acesso==='administracao'&&!admin){div.className='srv fechado';
   div.innerHTML='<b>🔒 '+s.nome+'</b><br><small>Somente administração</small>';}
  else{div.className='srv';
   div.innerHTML='<b>🟢 '+s.nome+'</b><br><small>'+(s.ip?s.ip+':'+s.porta:'endereço em breve')+'</small>';
   if(s.ip){const b=document.createElement('button');b.textContent='ENTRAR';
    b.onclick=function(){alert('Servidor escolhido: '+s.nome+' ('+s.ip+':'+s.porta+')');};
    div.appendChild(document.createElement('br'));div.appendChild(b);}}
  lista.appendChild(div);});}
async function checar(){
 const nick=document.getElementById('nick').value.trim();
 if(!nick){desenhar(false);return;}
 try{const r=await fetch('/apk/servidores/admin?nick='+encodeURIComponent(nick));
  const d=await r.json();desenhar(!!d.admin);}catch(e){desenhar(false);}}
document.getElementById('nick').addEventListener('change',checar);
desenhar(false);
</script></body></html>"""


def pagina():
    import json
    return PAGINA.replace("__SERVIDORES__", json.dumps(SERVIDORES, ensure_ascii=False))
