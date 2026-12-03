#!/usr/bin/env node
// payment-worker.js – Worker pour traiter les paiements en arrière-plan
// Lancer avec : node payment-worker.js

import express from 'express';
import cron from 'node-cron';
import bodyParser from 'body-parser';
import { validateWaveWebhook, validatePayTechIPN } from './payment-validator.js';

const app = express();
app.use(bodyParser.json());
app.use(bodyParser.urlencoded({ extended: true }));

// Stockage des paiements (en production, utiliser une BDD)
const payments = new Map();

// === Webhook Wave =====
app.post('/api/payments/wave/webhook', async (req, res) => {
  try {
    const valid = await validateWaveWebhook(req.body, req.get('Wave-Signature') || '');
    if (!valid) return res.status(400).send('Signature invalide');

    const event = JSON.parse(req.body);
    const s = event.data || {};
    const p = payments.get(s.client_reference);
    if (p && p.status === 'pending') {
      if (event.type === 'checkout.session.completed' && s.payment_status === 'succeeded') {
        p.status = 'success';
        p.transactionId = s.transaction_id;
      } else if (event.type === 'checkout.session.payment_failed') {
        p.status = 'failed';
      }
    }
    res.sendStatus(200);
  } catch (e) {
    console.error('Erreur webhook Wave:', e.message);
    res.status(500).send('Erreur');
  }
});

// === IPN PayTech ===
app.post('/api/payments/paytech/ipn', async (req, res) => {
  try {
    const valid = await validatePayTechIPN(req.body);
    if (!valid) return res.status(403).send('IPN non authentifiée');

    const p = payments.get(req.body.ref_command);
    if (p && p.status === 'pending') {
      if (Number(req.body.item_price) !== p.amount) p.status = 'failed';
      else if (req.body.type_event === 'sale_complete') {
        p.status = 'success';
        p.transactionId = req.body.token || req.body.ref_command;
      } else if (req.body.type_event === 'sale_canceled') {
        p.status = 'failed';
      }
    }
    res.send('OK');
  } catch (e) {
    console.error('Erreur IPN PayTech:', e.message);
    res.status(500).send('Erreur');
  }
}

// === Santé du worker ===
app.get('/health', (req, res) => res.json({ status: 'ok', uptime: process.uptime() }));

// Démarrage
const PORT = process.env.WORKER_PORT || 3001;
app.listen(PORT, () => console.log(`Worker de paiement prêt sur le port ${PORT}`));

// Tâche cron de nettoyage des paiements expirés (toutes les heures)
cron.schedule('0 * * * *', () => {
  const now = Date.now();
  for (const [ref, p] of payments) {
    if (now - p.createdAt > 24 * 60 * 60 * 1000) p.status = 'expired';
  }
  console.log('Nettoyage des paiements expirés effectué');
});