import {sign} from './sign.js';
import http from 'k6/http';
import ws from 'k6/ws';
import {Trend, Rate} from 'k6/metrics';
import {sleep} from 'k6';
const socket = new Trend('socket_ms',true), chat = new Trend('chat_ms',true), success=new Rate('correct');
export const options={vus:8,duration:'30s',thresholds:{socket_ms:['p(95)<250'],chat_ms:['p(95)<150'],correct:['rate==1']}};
export default function(){
  const user='00000000-0000-4000-8000-'+String(__VU).padStart(12,'0');
  const host='127.0.0.1:18181/internal/';
  const res=http.post('http://'+host+'v1/chat',JSON.stringify({text:'2+2?'}),{headers: {...sign('POST','/internal/v1/chat',JSON.stringify({text:'2+2?'})),Authorization:'Bearer '+user,'Content-Type':'application/json'}});
  chat.add(res.timings.duration);
  success.add(res.status===200 && res.json('text')==='4');
  let start=Date.now(), output='',done=false;
  ws.connect('ws://'+host+'v2/tutor',{headers:sign('GET','/internal/v2/tutor','')},s=>{
    s.on('open',()=>s.send(JSON.stringify({type:'auth',version:2,token:user,conversation_id:user+'-'+start+'-'+__ITER})));
    s.on('message',raw=>{
      const e=JSON.parse(raw);
      if(e.type==='ready') s.send(JSON.stringify({type:'text',text:'2+2?',client_message_id:'q'}));
      if(e.type==='delta') output+=e.data;
      if(e.type==='done'){done=true;s.close();}
    });
    s.setTimeout(()=>s.close(),5000);
  });
  socket.add(Date.now()-start);
  success.add(done && output==='4');
  sleep(0.1);
}
