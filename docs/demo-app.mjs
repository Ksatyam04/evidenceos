import { element, get, on, set } from './demo-common.mjs';
const manuals = {
  v1: [
    ['pressure', 'Pump pressure limit', 'During the test cycle the maximum pump pressure is 4.0 bar. Pause the test cycle if the approved demonstration fixture reports a higher value.'],
    ['inspection', 'Bearing inspection interval', 'Inspect the reference bearing after every 240 test cycles. Record the cycle count in the inspection log.'],
    ['handover', 'Shift handover', 'Record the pump identifier, the current test cycle and any unresolved fixture notes in the shift handover log.'],
  ],
  v2: [
    ['pressure', 'Pump pressure limit', 'During the test cycle the maximum pump pressure is 3.6 bar. Pause the test cycle if the approved demonstration fixture reports a higher value.'],
    ['inspection', 'Bearing inspection interval', 'Inspect the reference bearing after every 180 test cycles. Record the cycle count in the inspection log.'],
    ['handover', 'Shift handover', 'Record the pump identifier, the current test cycle and whether the station has a completed fixture review.'],
  ],
};
const stop = new Set('a about and are as at, be can could did do does every for from has have how i in is it me of on please should tell the to was what when where which who with'.replace(',', '').split(' '));
function tokens(text) {
  return (text.toLowerCase().match(/[\p{L}\p{N}]+/gu) ?? []).filter(term => !stop.has(term));
}
function rank(question, sections) {
  const keys = [...new Set(tokens(question))];
  const docs = sections.map(([, title, body]) => tokens(title + ' ' + body));
  const average = docs.reduce((sum, words) => sum + words.length, 0) / docs.length;
  return docs.map((words, i) => {
    const matches = keys.filter(key => words.includes(key));
    const score = matches.reduce((sum, key) => {
      const tf = words.filter(word => word === key).length;
      const df = docs.filter(doc => doc.includes(key)).length;
      return sum + Math.log(1 + (docs.length - df + .5) / (df + .5)) * (tf * 2.2) /
        (tf + 1.2 * (.25 + .75 * words.length / average));
    }, 0);
    return { section: sections[i], score, supports: matches.length >= Math.min(2, keys.length) && matches.length / keys.length >= .5 };
  }).filter(row => row.score > 0).sort((a, b) => b.score - a.score);
}
function renderDocument() {
  const version = get('version').value;
  get('document-sections').replaceChildren(...manuals[version].map(([id, title, body]) => {
    const section = element('section');
    section.id = 'passage-' + id;
    section.tabIndex = -1;
    section.append(element('h3', title), element('p', body));
    return section;
  }));
}
function clear() {
  get('quote').hidden = true;
  get('citation').hidden = true;
  get('matches').replaceChildren();
  get('empty').hidden = false;
  set('empty', 'Search results appear here.');
}
function search() {
  const version = get('version').value;
  const revision = 'Revision ' + version.slice(1);
  const question = get('question').value.trim();
  if (!question) return;
  clear();
  const ranked = rank(question, manuals[version]);
  const supported = ranked.find(row => row.supports);
  set('prompt', question);
  if (supported) {
    const [id, title, body] = supported.section;
    set('quote', body);
    set('citation', revision + ' · ' + title);
    get('citation').href = '#passage-' + id;
    get('quote').hidden = false;
    get('citation').hidden = false;
    set('status', 'Found a matching passage in ' + revision.toLowerCase() + '.');
  } else {
    set('status', 'The selected revision does not provide enough evidence to answer this question.');
  }
  get('matches').replaceChildren(...ranked.map(({ section: [, title, body] }) => {
    const item = element('li');
    item.append(element('strong', title), element('p', body)); return item;
  }));
  get('empty').hidden = ranked.length > 0;
  if (!ranked.length) set('empty', 'No matching passages in this revision.');
}
on('search-form', event => { event.preventDefault(); search(); }, 'submit');
on('example', () => { get('question').value = 'What is the pump pressure limit?'; search(); });
on('version', () => { renderDocument(); if (get('question').value.trim()) search(); }, 'change');
on('citation', event => {
  event.preventDefault();
  get('document').open = true;
  get(get('citation').hash.slice(1))?.focus();
});
renderDocument();
