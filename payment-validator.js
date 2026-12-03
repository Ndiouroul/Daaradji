// payment-validator.js – Validateurs de signatures de paiement

import crypto from 'node:crypto';

export async function validateWaveWebhook(body, header) {
  const parts = Object.fromEntries(header.split(',').map(kv => kv.split('=')));
  const t = parts.t;
  const signatures = header.split(',').filter(kv => kv.startsWith('v1=')).map(kv => kv.slice(3));
  const expected = crypto.createHmac('sha256', WAVE_WEBHOOK_SECRET).update(t + JSON.stringify(body)).digest('hex');
  const fresh = Math.abs(Date.now() / 1000 - Number(t)) < 300;
  const valid = fresh && signatures.some(s => s.length === expected.length && crypto.timingSafeEqual(Buffer.from(s), Buffer.from(expected)));
  return valid;
}

export async function validatePayTechIPN(body) {
  const sha = v => crypto.createHash('sha256').update(v).digest('hex');
  if (body.api_key_sha256 !== sha(PAYTECH_API_KEY) || body.api_secret_sha256 !== sha(PAYTECH_API_SECRET))
    return false;
  return true;
}

// Récupération des clés depuis l'environnement
const WAVE_WEBHOOK_SECRET = process.env.WAVE_WEBHOOK_SECRET;
const PAYTECH_API_KEY = process.env.PAYTECH_API_KEY;
const PAYTECH_API_SECRET = process.env.PAYTECH_API_SECRET;