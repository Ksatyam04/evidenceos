export const get = id => document.getElementById(id);
export const set = (id, value) => { get(id).textContent = value; };
export function element(tag, text) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  return node;
}
export function rows(id, values) {
  get(id).replaceChildren(...values.map(values => {
    const row = element('tr');
    for (const value of values) row.append(element('td', value));
    return row;
  }));
}
export function on(id, callback, event = 'click') {
  get(id).addEventListener(event, callback);
}
