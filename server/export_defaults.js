// Builds server/defaultQuestions.json from src/data/questions.js — the same
// question set the website ships with — so "Reset to Defaults" and the
// first-deploy auto-load always match what users see, including both career
// counselling PDFs (10th / 12th) and the Kannada translations.
const fs   = require('fs');
const path = require('path');
const { pathToFileURL } = require('url');

const src = pathToFileURL(path.join(__dirname, '..', 'src', 'data', 'questions.js')).href;

import(src).then(({ QUESTIONS }) => {
  const out = {};
  for (const [cat, qs] of Object.entries(QUESTIONS)) {
    out[cat] = qs.map((q) => ({
      part:           q.part,
      text:           q.text,
      indicator:      q.indicator,
      reversed:       Boolean(q.reversed),
      safetyQuestion: Boolean(q.safetyQuestion),
      partKn:         q.partKn || null,
      textKn:         q.textKn || null,
    }));
  }
  fs.writeFileSync(path.join(__dirname, 'defaultQuestions.json'), JSON.stringify(out, null, 2));
  console.log('Exported defaultQuestions.json —',
    Object.entries(out).map(([k, v]) => `${k}: ${v.length}`).join(', '));
}).catch((err) => { console.error(err); process.exit(1); });
