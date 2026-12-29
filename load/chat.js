import {sign} from './sign.js';
import http from 'k6/http';
import {check, sleep} from 'k6';

export const options = {
  vus: 8, duration: '30s',
  thresholds: {http_req_duration: ['p(95)<150'], checks: ['rate==1']},
};

export default function () {
  const user = '00000000-0000-4000-8000-' + String(__VU).padStart(12, '0');
  const response = http.post('http://127.0.0.1:18181/internal/v1/chat',
    JSON.stringify({text: '2+2?'}), {
      headers: {...sign('POST','/internal/v1/chat',JSON.stringify({text:'2+2?'})),Authorization: 'Bearer ' + user, 'Content-Type': 'application/json'},
    });
  check(response, {'correct reply': r => r.status === 200 && r.json('text') === '4'});
  sleep(0.1);
}
