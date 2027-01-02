from __future__ import annotations

import html

CATEGORY_DRILLDOWN_CONTAINER_KEY = "finance_category_drilldown"
CATEGORY_SELECTION_SUMMARY_TEMPLATE = r"""
<div class="finance-selection-summary" data-finance-selection-summary data-currency="__CURRENCY__" role="status" aria-live="polite" style="margin: 0.25rem 0 0.5rem; padding: 0.4rem 0.6rem; border: 1px solid rgba(128, 128, 128, 0.3); border-radius: 0.5rem; background: rgba(128, 128, 128, 0.08); font-size: 0.875rem; line-height: 1.4; font-variant-numeric: tabular-nums;">
  <span data-finance-selection-text>Running sum: select cells (drag across them) to total the amount column.</span>
</div>
<script>
(() => {
  const containerClass = "st-key-__CONTAINER_KEY__";
  const summaries = window.__financeSelectionSummaries || (window.__financeSelectionSummaries = new Map());
  const previous = summaries.get(containerClass);
  if (previous && previous.timer) clearInterval(previous.timer);
  const scriptEl = document.currentScript;
  let root = (scriptEl && scriptEl.closest("." + containerClass)) || document.querySelector("." + containerClass);
  if (!root) return;
  const state = { timer: null };
  summaries.set(containerClass, state);

  function findGridProps() {
    const scroller = root.querySelector(".stDataFrame .dvn-scroller");
    if (!scroller) return null;
    const fiberKey = Object.keys(scroller).find((key) => key.startsWith("__reactFiber$"));
    let fiber = fiberKey ? scroller[fiberKey] : null;
    while (fiber) {
      const props = fiber.memoizedProps;
      if (
        props &&
        props.gridSelection &&
        Array.isArray(props.columns) &&
        typeof props.getCellContent === "function"
      ) {
        return props;
      }
      fiber = fiber.return;
    }
    return null;
  }

  function numberFromCell(cell) {
    if (cell === null || cell === undefined) return null;
    let value = cell;
    if (typeof cell === "object") {
      if ("data" in cell) value = cell.data;
      else if (typeof cell.displayData === "string") value = cell.displayData;
      else if (typeof cell.displayValue === "string") value = cell.displayValue;
    }
    if (typeof value === "number") return Number.isFinite(value) ? value : null;
    if (typeof value === "string") {
      const parsed = Number.parseFloat(value.replace(/[^0-9.-]/g, ""));
      return Number.isFinite(parsed) ? parsed : null;
    }
    return null;
  }

  function formatAmount(value, currency) {
    const sign = value < 0 ? "-" : "";
    const fixed = Math.abs(value).toFixed(2);
    const parts = fixed.split(".");
    const whole = parts[0].replace(/\B(?=(\d{3})+(?!\d))/g, ",");
    const amount = sign + whole + "." + parts[1];
    return currency ? currency + " " + amount : amount;
  }

  function update() {
    if (!document.body.contains(root)) {
      const currentRoot = document.querySelector("." + containerClass);
      if (!currentRoot) {
        if (state.timer) clearInterval(state.timer);
        summaries.delete(containerClass);
        return;
      }
      root = currentRoot;
    }
    const summary = root.querySelector("[data-finance-selection-summary]");
    const text = summary && summary.querySelector("[data-finance-selection-text]");
    if (!summary || !text) return;
    const grid = findGridProps();
    if (!grid) return;
    const amountIndex = grid.columns.findIndex(
      (column) => String((column && (column.title || column.name)) || "").trim().toLowerCase() === "amount"
    );
    if (amountIndex < 0) return;
    const selection = grid.gridSelection || {};
    const ranges = [];
    if (selection.current && selection.current.range) ranges.push(selection.current.range);
    if (selection.current && Array.isArray(selection.current.rangeStack)) {
      for (const range of selection.current.rangeStack) if (range) ranges.push(range);
    }
    let selectedCells = 0;
    let amountCells = 0;
    let total = 0;
    const seen = new Set();
    for (const range of ranges) {
      const x = Number(range.x);
      const y = Number(range.y);
      const width = Number(range.width);
      const height = Number(range.height);
      if (![x, y, width, height].every(Number.isFinite) || width <= 0 || height <= 0) continue;
      selectedCells += width * height;
      if (amountIndex < x || amountIndex >= x + width) continue;
      for (let row = y; row < y + height; row += 1) {
        const slot = amountIndex + ":" + row;
        if (seen.has(slot)) continue;
        seen.add(slot);
        let cell;
        try {
          cell = grid.getCellContent([amountIndex, row]);
        } catch (error) {
          continue;
        }
        const value = numberFromCell(cell);
        if (value === null) continue;
        amountCells += 1;
        total += value;
      }
    }
    const currency = summary.getAttribute("data-currency") || "";
    if (selectedCells === 0) {
      text.textContent = "Running sum: select cells (drag across them) to total the amount column.";
      return;
    }
    if (amountCells === 0) {
      text.textContent = "Selected " + selectedCells + (selectedCells === 1 ? " cell" : " cells") +
        " · include the amount column to see a running sum.";
      return;
    }
    text.textContent = "Running sum: " + formatAmount(total, currency) + " · " +
      amountCells + (amountCells === 1 ? " amount cell" : " amount cells") + " selected";
  }

  state.timer = setInterval(update, 80);
  update();
})();
</script>
"""


def category_selection_summary_html(currency: str) -> str:
    return (
        CATEGORY_SELECTION_SUMMARY_TEMPLATE.replace(
            "__CONTAINER_KEY__", CATEGORY_DRILLDOWN_CONTAINER_KEY
        ).replace("__CURRENCY__", html.escape(str(currency or ""), quote=True))
    )
