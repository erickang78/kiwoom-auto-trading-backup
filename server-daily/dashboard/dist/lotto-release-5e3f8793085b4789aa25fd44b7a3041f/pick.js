'use strict';

const numberCount = 45;
const status = document.getElementById('pick-status');
const regenerate = document.getElementById('regenerate');
const games = document.getElementById('games');
const gameCount = document.getElementById('game-count');

function weightedPick(weights, random = Math.random) {
  const available = weights.map((weight, index) => ({ number: index + 1, weight }));
  const selected = [];
  for (let i = 0; i < 6; i++) {
    const total = available.reduce((sum, entry) => sum + entry.weight, 0);
    let remaining = random() * total;
    const index = available.findIndex(entry => (remaining -= entry.weight) < 0);
    selected.push(available.splice(index, 1)[0].number);
  }
  return selected.sort((a, b) => a - b);
}

function generateGames(weights, history, count) {
  const picks = new Map();
  while (picks.size < count) {
    const pick = weightedPick(weights);
    const key = pick.join(',');
    if (!history.has(key)) picks.set(key, pick);
  }
  return [...picks.values()];
}

function gameRows(picks) {
  return picks.map((pick, index) => {
    const row = document.createElement('li');
    const label = document.createElement('strong');
    label.textContent = (index + 1) + '게임';
    const numbers = document.createElement('div');
    numbers.className = 'numbers';
    for (const number of pick) {
      const ball = document.createElement('span');
      ball.className = 'ball g' + Math.min(4, Math.floor((number - 1) / 10));
      ball.textContent = number;
      numbers.append(ball);
    }
    row.append(label, numbers);
    return row;
  });
}

async function initialize() {
  try {
    const response = await fetch('result.txt', { cache: 'no-cache' });
    if (!response.ok) throw new Error('HTTP ' + response.status);
    const draws = (await response.text()).split(/\r?\n/).filter(line => line.trim())
      .map(line => JSON.parse(line)).filter(draw => draw.returnValue === 'success');
    if (!draws.length) throw new Error('No draws');

    const weights = Array(numberCount).fill(0);
    const history = new Set();
    for (const draw of draws) {
      const numbers = Array.from({ length: 6 }, (_, i) => draw['drwtNo' + (i + 1)]);
      for (const number of numbers) weights[number - 1]++;
      history.add(numbers.sort((a, b) => a - b).join(','));
    }
    if (weights.filter(weight => weight > 0).length < 7) throw new Error('Insufficient number history');

    const latest = Math.max(...draws.map(draw => draw.drwNo));
    const source = '저장된 ' + draws.length.toLocaleString('ko-KR') + '개 회차 기준 · 최신 ' + latest + '회';
    status.textContent = source;
    let pending;
    const saveStatus = document.getElementById('save-status');
    const update = async () => {
      regenerate.disabled = true;
      gameCount.disabled = true;
      if (!pending) {
        pending = { id: crypto.randomUUID(), games: generateGames(weights, history, Number(gameCount.value)) };
        games.replaceChildren(...gameRows(pending.games));
      }
      saveStatus.textContent = '번호를 저장하는 중…';
      try {
        const response = await fetch(historyUrl, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(pending),
        });
        if (!response.ok) throw new Error('HTTP ' + response.status);
        const saved = await response.json();
        pending = undefined;
        regenerate.textContent = '번호 뽑기';
        saveStatus.textContent = saved.date + ' ' + saved.time + '에 저장했습니다.';
        await loadHistory(saved.date);
      } catch (error) {
        console.error(error);
        regenerate.textContent = '저장 다시 시도';
        saveStatus.textContent = '번호를 저장하지 못했습니다. 다시 시도해 주세요.';
      } finally {
        regenerate.disabled = false;
        gameCount.disabled = Boolean(pending);
      }
    };
    regenerate.addEventListener('click', update);
    regenerate.disabled = false;
    gameCount.disabled = false;
  } catch (error) {
    console.error(error);
    status.textContent = '당첨 이력을 불러오지 못했습니다. 페이지를 새로고침해 주세요.';
  }
}

const historyUrl = '/ops/lotto/history';
const savedDate = document.getElementById('saved-date');
const historyStatus = document.getElementById('history-status');
const savedGames = document.getElementById('saved-games');
let historyRequest = 0;

async function loadHistory(date = '') {
  const sequence = ++historyRequest;
  try {
    const query = date ? '?date=' + encodeURIComponent(date) : '';
    const response = await fetch(historyUrl + query, { cache: 'no-store' });
    if (!response.ok) throw new Error('HTTP ' + response.status);
    const history = await response.json();
    if (sequence !== historyRequest) return;
    savedDate.replaceChildren(...history.dates.map(value => new Option(value, value)));
    if (!history.dates.length) savedDate.add(new Option('기록 없음', ''));
    savedDate.value = history.date;
    savedDate.disabled = !history.dates.length;
    historyStatus.textContent = history.batches.length ? history.batches.length + '회 뽑기' : '저장된 번호가 없습니다.';
    savedGames.replaceChildren(...history.batches.map(batch => {
      const group = document.createElement('details');
      const title = document.createElement('summary');
      title.textContent = batch.time + ' · ' + batch.games.length + '게임';
      const list = document.createElement('ol');
      list.className = 'games';
      list.append(...gameRows(batch.games));
      group.append(title, list);
      return group;
    }));
    if (savedGames.firstElementChild) savedGames.firstElementChild.open = true;
  } catch (error) {
    console.error(error);
    if (sequence === historyRequest) historyStatus.textContent = '저장 기록을 불러오지 못했습니다.';
  }
}

savedDate.addEventListener('change', () => loadHistory(savedDate.value));
loadHistory();
initialize();
