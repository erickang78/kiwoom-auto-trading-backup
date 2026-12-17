'use strict';

const $ = id => document.getElementById(id);
const numberFormat = new Intl.NumberFormat('ko-KR');
const pageSize = 10;
let draws = [];
let visibleDraws = [];
let page = 0;

function element(tag, label, className) {
  const node = document.createElement(tag);
  if (label !== undefined) node.textContent = label;
  if (className) node.className = className;
  return node;
}

function ball(number) {
  return element('span', number, 'ball g' + Math.min(4, Math.floor((number - 1) / 10)));
}

function winningNumbers(draw) {
  return Array.from({ length: 6 }, (_, index) => draw['drwtNo' + (index + 1)]);
}

function renderLatest(draw) {
  $('round').textContent = draw.drwNo + '회 당첨번호';
  $('date').textContent = draw.drwNoDate.replaceAll('-', '.');
  $('date').dateTime = draw.drwNoDate;
  const bonus = element('span', undefined, 'bonus-group');
  bonus.append(ball(draw.bnusNo), element('span', '보너스', 'bonus-label'));
  $('winning').replaceChildren(...winningNumbers(draw).map(ball), element('span', '+', 'plus'), bonus);
  const prizes = [['1등 당첨금 (1인)', numberFormat.format(draw.firstWinamnt) + '원'],
    ['1등 당첨자', numberFormat.format(draw.firstPrzwnerCo) + '명']];
  $('prizes').replaceChildren(...prizes.map(([label, value]) => {
    const group = element('div');
    group.append(element('dt', label), element('dd', value));
    return group;
  }));
}

function renderHistory() {
  const pageCount = Math.ceil(visibleDraws.length / pageSize);
  const rows = visibleDraws.slice(page * pageSize, (page + 1) * pageSize).map(draw => {
    const row = element('tr');
    const numbers = element('div', undefined, 'numbers');
    numbers.append(...winningNumbers(draw).map(ball));
    const numbersCell = element('td');
    numbersCell.append(numbers);
    const bonusCell = element('td');
    bonusCell.append(ball(draw.bnusNo));
    row.append(element('td', draw.drwNo + '회'), element('td', draw.drwNoDate.replaceAll('-', '.')), numbersCell, bonusCell);
    return row;
  });
  $('history-rows').replaceChildren(...rows);
  $('prev').disabled = page === 0;
  $('next').disabled = page + 1 >= pageCount;
  $('page').textContent = pageCount ? (page + 1) + ' / ' + pageCount : '';
}

function renderStats() {
  const limit = $('period').value;
  const sample = limit === 'all' ? draws : draws.slice(0, Number(limit));
  const counts = Array(45).fill(0);
  for (const draw of sample) {
    for (const number of winningNumbers(draw)) counts[number - 1]++;
  }
  const sorted = counts.map((count, index) => ({ number: index + 1, count }))
    .sort((a, b) => b.count - a.count || a.number - b.number);
  const maximum = sorted[0].count || 1;
  $('ranking').replaceChildren(...sorted.slice(0, 8).map(({ number, count }) => {
    const item = element('li');
    const track = element('span', undefined, 'track');
    const bar = element('span');
    bar.style.width = (count / maximum * 100) + '%';
    track.setAttribute('aria-hidden', 'true');
    track.append(bar);
    item.append(ball(number), track, element('span', count + '회', 'count'));
    return item;
  }));
  $('all-numbers').replaceChildren(...counts.map((count, index) => {
    const item = element('div');
    item.append(ball(index + 1), element('span', count + '회'));
    return item;
  }));
}

$('search').addEventListener('submit', event => {
  event.preventDefault();
  if (!draws.length) return;
  const query = $('query').value.trim().replace(/\s*회$/, '');
  visibleDraws = query ? draws.filter(draw => String(draw.drwNo) === query) : draws;
  page = 0;
  $('feedback').hidden = !query;
  $('feedback').textContent = visibleDraws.length ? query + '회 조회 결과 · 전체를 보려면 입력을 지우세요.' : '해당 회차를 찾을 수 없습니다.';
  renderHistory();
});
$('query').addEventListener('input', () => {
  if (!$('query').value.trim() && visibleDraws !== draws) $('search').requestSubmit();
});
$('prev').addEventListener('click', () => { page--; renderHistory(); });
$('next').addEventListener('click', () => { page++; renderHistory(); });
$('period').addEventListener('change', renderStats);

async function loadDraws() {
  try {
    const response = await fetch('result.txt', { cache: 'no-cache' });
    if (!response.ok) throw new Error('HTTP ' + response.status);
    draws = (await response.text()).split(/\r?\n/).filter(line => line.trim()).map(line => JSON.parse(line))
      .filter(draw => draw.returnValue === 'success').sort((a, b) => b.drwNo - a.drwNo);
    if (!draws.length) throw new Error('No draws');
    visibleDraws = draws;
    const latest = draws[0];
    $('coverage').textContent = draws.at(-1).drwNo + '회부터 ' + latest.drwNo + '회까지';
    $('range').textContent = '총 ' + numberFormat.format(draws.length) + '개 회차';
    renderLatest(latest);
    renderHistory();
    renderStats();
  } catch (error) {
    console.error(error);
    $('coverage').textContent = '당첨 이력을 불러오지 못했습니다. 페이지를 새로고침해 주세요.';
  }
}

loadDraws();
