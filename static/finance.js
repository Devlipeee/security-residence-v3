(() => {
    const dataElement = document.getElementById('finance-chart-data');
    const rows = [...document.querySelectorAll('.finance-category-select')];
    const clearButton = document.getElementById('clear-cost-selection');
    const generalTrend = document.getElementById('trend-general');
    const selectedTrend = document.getElementById('trend-selected');
    const canvas = document.getElementById('category-trend-canvas');

    if (!dataElement || !rows.length || !canvas) return;

    const labels = JSON.parse(dataElement.dataset.labels || '[]');
    const series = JSON.parse(dataElement.dataset.series || '[]');
    const selection = new Set();
    const colors = ['#3266a4', '#28714e', '#a23d40', '#8a641c', '#7651a8', '#217c83', '#aa5b27', '#596779'];

    function renderChart() {
        const selected = series.filter(item => selection.has(item.name));
        const active = selected.length > 0;
        generalTrend.hidden = active;
        selectedTrend.hidden = !active;
        clearButton.hidden = !active;
        document.getElementById('trend-caption').textContent = active
            ? 'Evolução das categorias selecionadas.'
            : 'Comparação do total mensal.';

        if (!active) return;

        const ratio = window.devicePixelRatio || 1;
        const width = Math.max(canvas.clientWidth, 280);
        const height = 220;
        canvas.width = width * ratio;
        canvas.height = height * ratio;
        const context = canvas.getContext('2d');
        context.scale(ratio, ratio);
        context.clearRect(0, 0, width, height);

        const values = selected.flatMap(item => item.values);
        const maxValue = Math.max(...values, 1);
        const left = 42;
        const right = 12;
        const top = 14;
        const bottom = 34;
        const plotWidth = width - left - right;
        const plotHeight = height - top - bottom;

        context.font = '12px system-ui, sans-serif';
        context.fillStyle = '#657384';
        context.strokeStyle = '#dfe3e3';
        context.lineWidth = 1;
        context.beginPath();
        context.moveTo(left, top);
        context.lineTo(left, height - bottom);
        context.lineTo(width - right, height - bottom);
        context.stroke();

        labels.forEach((label, index) => {
            const x = left + (labels.length < 2 ? 0 : plotWidth * index / (labels.length - 1));
            context.fillText(label, Math.max(left - 8, x - 16), height - 10);
        });

        const legend = document.getElementById('category-trend-legend');
        legend.replaceChildren();
        selected.forEach((item, index) => {
            const color = colors[index % colors.length];
            context.strokeStyle = color;
            context.lineWidth = 2.5;
            context.beginPath();
            item.values.forEach((value, pointIndex) => {
                const x = left + (labels.length < 2 ? 0 : plotWidth * pointIndex / (labels.length - 1));
                const y = top + plotHeight * (1 - value / maxValue);
                if (pointIndex === 0) context.moveTo(x, y);
                else context.lineTo(x, y);
            });
            context.stroke();

            const legendItem = document.createElement('span');
            legendItem.className = 'finance-legend-item';
            const swatch = document.createElement('span');
            swatch.className = 'finance-legend-swatch';
            swatch.style.backgroundColor = color;
            const name = document.createElement('span');
            name.textContent = item.name;
            legendItem.append(swatch, name);
            legend.append(legendItem);
        });
    }

    function toggleRow(row) {
        const category = row.dataset.category;
        if (selection.has(category)) selection.delete(category);
        else selection.add(category);
        row.setAttribute('aria-pressed', selection.has(category) ? 'true' : 'false');
        renderChart();
    }

    rows.forEach(row => {
        row.addEventListener('click', () => toggleRow(row));
        row.addEventListener('keydown', event => {
            if (event.key === 'Enter' || event.key === ' ') {
                event.preventDefault();
                toggleRow(row);
            }
        });
    });

    clearButton.addEventListener('click', () => {
        selection.clear();
        rows.forEach(row => row.setAttribute('aria-pressed', 'false'));
        renderChart();
    });

    window.addEventListener('resize', renderChart);
})();
