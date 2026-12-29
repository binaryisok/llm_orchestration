import crypto from 'k6/crypto';

export function sign(method, path, body, user) {
  const timestamp = String(Math.floor(Date.now()/1000));
  const nonce = 'xxxxxxxx-xxxx-4xxx-8xxx-xxxxxxxxxxxx'.replace(/x/g, () => Math.floor(Math.random()*16).toString(16));
  const payload = [method, path, timestamp, nonce, user, body].join('\n');
  return {'X-User-ID':user,'X-Timestamp':timestamp, 'X-Nonce':nonce,
    'X-Signature':crypto.hmac('sha256', __ENV.LLM_HMAC_SECRET, payload, 'hex')};
}
