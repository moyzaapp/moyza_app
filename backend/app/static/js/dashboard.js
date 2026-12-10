/*
 * Inicio (/dashboard). PLAN_DASHBOARD_INICIO.md.
 *
 *  - Gráfico de tendencia (PLAN_SEIS_CAMBIOS_DICIEMBRE.md §F): cada bloque
 *    [data-trend] trae en el atributo el JSON de `DashboardService.trend_dataset`
 *    (12 semanas, cinco métricas y una serie por comercial). Selector de
 *    métrica (y de comercial en el admin): una métrica = barras por semana
 *    (admin con «Todos»: apiladas por comercial, 5 con nombre + «Otros»);
 *    «Todo» = una línea por métrica. Se cambia con `chart.update()`, sin
 *    recrear el canvas ni pedir nada al servidor. La selección se guarda en
 *    localStorage (`moyza.trend.metric`, `moyza.trend.agent`); un valor que ya
 *    no está en el selector se ignora. La tabla de respaldo y el `aria-label`
 *    del canvas siguen a la selección. Paleta y opciones de
 *    references/charts.md del skill. Si Chart.js no carga: banner ámbar y la
 *    tabla de datos queda abierta.
 *  - Ventanas al iniciar sesión: se abren una vez por inicio de sesión.
 *    El login deja la cookie `moyza_welcome=1` (2 min); al cargar el Inicio,
 *    si la cookie existe se abren los modales marcados con
 *    [data-auto-open-on-login] y la cookie se borra. Si hay varios, **en
 *    orden** (`data-auto-open-on-login="1"`, `"2"`…; sin número, al final y en
 *    orden del documento): el siguiente se abre cuando se cierra el anterior
 *    (evento `ui:modal-closed` de ui.js). Hoy, agente: primero «Propiedades
 *    nuevas por revisar», después «Compradores que requieren atención»; admin:
 *    primero «Propiedades por corregir», después «Compradores sin gestionar»
 *    (PLAN_REVISION_PROPIEDADES_NUEVAS.md P2). Volver al Inicio en la misma
 *    sesión no las reabre; quedan los botones para hacerlo a mano.
 */
(function () {
  'use strict';

  var INK = '#374151';
  var MUTED = '#6B7280';
  var GRID = '#F3F4F6';

  function chartFallback(canvas) {
    var section = canvas.closest('section');
    var banner = document.createElement('div');
    banner.className = 'mb-3 rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900';
    banner.setAttribute('role', 'status');
    banner.textContent = 'No se pudieron cargar las gráficas. Los datos están en la tabla.';
    var wrap = canvas.parentElement;
    wrap.parentElement.insertBefore(banner, wrap);
    wrap.classList.add('hidden');
    if (section) section.querySelectorAll('details').forEach(function (d) { d.open = true; });
  }

  var METRIC_KEY = 'moyza.trend.metric';
  var AGENT_KEY = 'moyza.trend.agent';
  var ALL_AGENTS = 'all';
  var ALL_METRICS = 'todo';

  function storageGet(key) {
    try { return window.localStorage.getItem(key); } catch (e) { return null; }
  }

  function storageSet(key, value) {
    try { window.localStorage.setItem(key, value); } catch (e) { /* modo privado: sin memoria */ }
  }

  function hasOption(select, value) {
    return Array.prototype.some.call(select.options, function (o) { return o.value === value; });
  }

  function sum(values) {
    return values.reduce(function (a, b) { return a + b; }, 0);
  }

  // Lo que se ve con una selección: tipo, series (etiqueta, datos, color) y textos
  function buildView(data, metric, agent, team) {
    var agentName = null;
    if (agent !== ALL_AGENTS) {
      var found = data.agents.filter(function (a) { return String(a.id) === agent; })[0];
      agentName = found ? found.name : null;
    }
    var valuesOf = function (key) {
      return agent === ALL_AGENTS ? data.totals[key] : (data.series[key][agent] || data.weeks.map(function () { return 0; }));
    };
    var who = agentName || (team ? 'todo el equipo' : '');

    if (metric === ALL_METRICS) {
      return {
        type: 'line', stacked: false, who: who, metricLabel: 'Todas las métricas',
        series: data.metrics.map(function (m) { return { label: m.label, data: valuesOf(m.key), color: m.color }; })
      };
    }

    var info = data.metrics.filter(function (m) { return m.key === metric; })[0];
    if (team && agent === ALL_AGENTS) {
      // Barras apiladas: los 5 comerciales con más resultados en la métrica, el resto «Otros»
      var ranked = data.agents
        .map(function (a) { return { name: a.name, data: data.series[metric][a.id] }; })
        .filter(function (a) { return sum(a.data) > 0; })
        .sort(function (x, y) { return sum(y.data) - sum(x.data); });
      var named = ranked.slice(0, data.named_agents);
      var rest = ranked.slice(data.named_agents);
      var series = named.map(function (a, i) { return { label: a.name, data: a.data, color: data.palette[i] }; });
      if (rest.length) {
        series.push({
          label: 'Otros',
          data: data.weeks.map(function (_, w) { return sum(rest.map(function (a) { return a.data[w]; })); }),
          color: data.others_color
        });
      }
      return { type: 'bar', stacked: true, who: who, metricLabel: info.label, series: series, total: data.totals[metric] };
    }
    return {
      type: 'bar', stacked: false, who: who, metricLabel: info.label,
      series: [{ label: info.label, data: valuesOf(metric), color: info.color }]
    };
  }

  function datasetFor(view, s) {
    if (view.type === 'line') {
      return {
        type: 'line', label: s.label, data: s.data, borderColor: s.color, backgroundColor: s.color,
        borderWidth: 2, tension: 0.3, cubicInterpolationMode: 'monotone', pointRadius: 2, pointHoverRadius: 5
      };
    }
    return {
      type: 'bar', label: s.label, data: s.data, backgroundColor: s.color,
      borderRadius: 4, maxBarThickness: 28, categoryPercentage: 0.7, stack: 'trend'
    };
  }

  // Totales por semana de lo que se ve (barras apiladas: la suma de la pila)
  function weekTotals(view) {
    if (view.total) return view.total;
    if (view.series.length === 1) return view.series[0].data;
    return null;
  }

  function describe(view, data, title) {
    var weeks = data.weeks.length;
    var last = data.weeks.length - 1;
    var scope = view.who ? ' de ' + view.who : '';
    if (view.type === 'line') {
      var parts = view.series.map(function (s) { return s.label + ' ' + sum(s.data); });
      return {
        summary: 'Últimas ' + weeks + ' semanas' + scope + ': ' + parts.join(' · ') + '.',
        aria: title + '. Todas las métricas' + scope + ', una línea por métrica, últimas ' + weeks +
          ' semanas comerciales. Totales: ' + parts.join(', ') + '. Datos en la tabla siguiente.'
      };
    }
    var totals = weekTotals(view);
    var total = sum(totals);
    return {
      summary: view.metricLabel + scope + ': ' + total + ' en ' + weeks + ' semanas · esta semana ' + totals[last] + '.',
      aria: title + '. ' + view.metricLabel + scope + (view.stacked ? ', barras apiladas por comercial' : ', barras por semana') +
        ', últimas ' + weeks + ' semanas comerciales. Total ' + total + '; semana del ' + data.weeks[last] + ': ' +
        totals[last] + '. Datos en la tabla siguiente.'
    };
  }

  function cell(tag, text, className, scope) {
    var el = document.createElement(tag);
    el.className = className;
    if (scope) el.setAttribute('scope', scope);
    el.textContent = text;
    return el;
  }

  function fillTable(root, view, data) {
    var head = root.querySelector('[data-trend-head]');
    var body = root.querySelector('[data-trend-body]');
    if (!head || !body) return;
    var columns = view.series.slice();
    if (view.stacked && view.total) columns.push({ label: 'Total', data: view.total });
    head.textContent = '';
    head.appendChild(cell('th', 'Semana', 'text-left px-3 py-2 font-semibold text-gray-500', 'col'));
    columns.forEach(function (c) { head.appendChild(cell('th', c.label, 'text-right px-3 py-2 font-semibold text-gray-500', 'col')); });
    body.textContent = '';
    data.weeks.forEach(function (label, w) {
      var row = document.createElement('tr');
      row.appendChild(cell('th', label, 'text-left px-3 py-2 font-medium text-gray-700', 'row'));
      columns.forEach(function (c) { row.appendChild(cell('td', String(c.data[w]), 'text-right px-3 py-2 tabular-nums text-gray-700')); });
      body.appendChild(row);
    });
    var caption = root.querySelector('[data-trend-caption]');
    if (caption) caption.textContent = root.getAttribute('data-trend-title') + ': ' + view.metricLabel + (view.who ? ' de ' + view.who : '');
  }

  function chartOptions(data) {
    return {
      responsive: true,
      maintainAspectRatio: false,
      interaction: { mode: 'index', intersect: false },
      plugins: {
        legend: { position: 'bottom', labels: { boxWidth: 12, boxHeight: 12, usePointStyle: true, color: INK, font: { size: 12 } } },
        tooltip: {
          backgroundColor: '#111827', titleColor: '#F9FAFB', bodyColor: '#F9FAFB', footerColor: '#F9FAFB', padding: 10, cornerRadius: 8,
          callbacks: {
            // Tramo completo de la semana comercial («vie 4 dic 14:00 – vie 11 dic 14:00 2026»)
            title: function (items) { return items.length ? data.week_ranges[items[0].dataIndex] : ''; },
            // Barras apiladas: total de la semana bajo los comerciales
            footer: function (items) {
              if (!items.length || !items[0].chart.options.scales.y.stacked) return '';
              return 'Total: ' + sum(items.map(function (i) { return i.parsed.y || 0; }));
            }
          }
        }
      },
      scales: {
        x: { stacked: false, grid: { display: false }, ticks: { color: MUTED, font: { size: 11 } } },
        y: { stacked: false, beginAtZero: true, suggestedMax: 4, grid: { color: GRID }, ticks: { color: MUTED, font: { size: 11 }, precision: 0 }, border: { display: false } }
      }
    };
  }

  function mountTrend(root) {
    var data;
    try { data = JSON.parse(root.getAttribute('data-trend')); } catch (e) { return; }
    var canvas = root.querySelector('canvas');
    var metricSelect = root.querySelector('[data-trend-metric]');
    var agentSelect = root.querySelector('[data-trend-agent]');
    if (!data || !canvas || !metricSelect) return;
    var team = !!agentSelect;
    var title = root.getAttribute('data-trend-title') || '';
    var canvasWrap = root.querySelector('[data-trend-canvas]');
    var emptyBox = root.querySelector('[data-trend-empty]');
    var summary = root.querySelector('[data-trend-summary]');

    // Selección guardada (valores que ya no existen, p. ej. un comercial dado de baja, se ignoran)
    var savedMetric = storageGet(METRIC_KEY);
    if (savedMetric && hasOption(metricSelect, savedMetric)) metricSelect.value = savedMetric;
    if (agentSelect) {
      var savedAgent = storageGet(AGENT_KEY);
      if (savedAgent && hasOption(agentSelect, savedAgent)) agentSelect.value = savedAgent;
    }

    var hasChart = typeof window.Chart !== 'undefined';
    if (!hasChart) chartFallback(canvas);
    var chart = null;

    function render() {
      var view = buildView(data, metricSelect.value, agentSelect ? agentSelect.value : ALL_AGENTS, team);
      var texts = describe(view, data, title);
      var empty = view.series.every(function (s) { return sum(s.data) === 0; });
      fillTable(root, view, data);
      if (summary) summary.textContent = texts.summary;
      canvas.setAttribute('aria-label', texts.aria);
      if (emptyBox) {
        emptyBox.classList.toggle('hidden', !empty);
        var emptyTitle = emptyBox.querySelector('p');
        if (emptyTitle) emptyTitle.textContent = 'Sin datos en las últimas ' + data.weeks.length + ' semanas';
      }
      if (!hasChart) return;
      canvasWrap.classList.toggle('hidden', empty);
      if (empty) return;

      var datasets = view.series.map(function (s) { return datasetFor(view, s); });
      // Apiladas: siempre (nombra a los comerciales); una sola serie: el selector ya la nombra
      var showLegend = view.stacked || datasets.length > 1;
      if (!chart) {
        var options = chartOptions(data);
        options.scales.x.stacked = view.stacked;
        options.scales.y.stacked = view.stacked;
        options.plugins.legend.display = showLegend;
        chart = new window.Chart(canvas, { type: 'bar', data: { labels: data.weeks, datasets: datasets }, options: options });
        return;
      }
      chart.data.datasets = datasets;
      chart.options.scales.x.stacked = view.stacked;
      chart.options.scales.y.stacked = view.stacked;
      chart.options.plugins.legend.display = showLegend;
      chart.update();
    }

    metricSelect.addEventListener('change', function () { storageSet(METRIC_KEY, metricSelect.value); render(); });
    if (agentSelect) {
      agentSelect.addEventListener('change', function () { storageSet(AGENT_KEY, agentSelect.value); render(); });
    }
    render();
  }

  document.querySelectorAll('[data-trend]').forEach(mountTrend);

  // ---- Ventana de compradores sin atender (una vez por inicio de sesión) --

  var WELCOME_COOKIE = 'moyza_welcome';

  function hasCookie(name) {
    return document.cookie.split(';').some(function (c) { return c.trim().indexOf(name + '=') === 0; });
  }

  function deleteCookie(name) {
    document.cookie = name + '=; Max-Age=0; path=/; SameSite=Lax';
  }

  var justLoggedIn = hasCookie(WELCOME_COOKIE);
  // Se consume siempre: si no hay compradores pendientes el modal no existe y
  // la marca no debe quedar viva para la siguiente visita al Inicio.
  if (justLoggedIn) deleteCookie(WELCOME_COOKIE);

  if (justLoggedIn && window.UI) {
    var queue = [];
    Array.prototype.forEach.call(document.querySelectorAll('[data-auto-open-on-login]'), function (marker, index) {
      var modal = marker.closest('[role="dialog"]');
      if (!modal || queue.some(function (q) { return q.modal === modal; })) return;
      var order = parseInt(marker.getAttribute('data-auto-open-on-login'), 10);
      queue.push({ modal: modal, order: isNaN(order) ? 1000 + index : order });
    });
    queue.sort(function (a, b) { return a.order - b.order; });

    var openNext = function () {
      var next = queue.shift();
      if (!next) return;
      if (queue.length) {
        next.modal.addEventListener('ui:modal-closed', function onClosed() {
          next.modal.removeEventListener('ui:modal-closed', onClosed);
          // Tras la animación de cierre y la vuelta del foco
          setTimeout(openNext, 150);
        });
      }
      window.UI.openModal(next.modal.id);
    };
    openNext();
  }
})();
