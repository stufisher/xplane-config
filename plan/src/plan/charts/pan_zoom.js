// Zoom and pan for an SVG in the element hostId by changing its viewBox:
// wheel zooms about the cursor, drag pans, double-click resets. It waits for
// the element, which arrives after the call that creates it.
window.panZoom = (hostId) => {
  const start = () => {
    const host = document.getElementById(hostId);
    const svg = host && host.querySelector("svg");
    if (!svg) return setTimeout(start, 50);
    // Fill the host, the whole chart in view
    svg.setAttribute("width", "100%");
    svg.setAttribute("height", "100%");
    const box = svg.viewBox.baseVal;
    const full = [box.x, box.y, box.width, box.height];
    let view = full.slice();
    const show = () => svg.setAttribute("viewBox", view.join(" "));
    // Screen point to chart units, through the given or current transform
    const toChart = (e, matrix) => {
      const p = svg.createSVGPoint();
      p.x = e.clientX;
      p.y = e.clientY;
      return p.matrixTransform((matrix || svg.getScreenCTM()).inverse());
    };
    svg.addEventListener("wheel", (e) => {
      e.preventDefault();
      const p = toChart(e);
      const w = Math.min(full[2], Math.max(full[2] / 20, view[2] * (e.deltaY < 0 ? 0.85 : 1 / 0.85)));
      const k = w / view[2];
      view = [p.x - (p.x - view[0]) * k, p.y - (p.y - view[1]) * k, w, view[3] * k];
      show();
    }, { passive: false });
    let drag = null;
    svg.addEventListener("pointerdown", (e) => {
      e.preventDefault();
      const matrix = svg.getScreenCTM();
      drag = { matrix, start: toChart(e, matrix), view: view.slice() };
      svg.setPointerCapture(e.pointerId);
      svg.classList.add("dragging");
    });
    svg.addEventListener("pointermove", (e) => {
      if (!drag) return;
      const p = toChart(e, drag.matrix);
      view[0] = drag.view[0] - (p.x - drag.start.x);
      view[1] = drag.view[1] - (p.y - drag.start.y);
      show();
    });
    const stop = () => { drag = null; svg.classList.remove("dragging"); };
    svg.addEventListener("pointerup", stop);
    svg.addEventListener("pointercancel", stop);
    svg.addEventListener("dblclick", () => { view = full.slice(); show(); });
  };
  start();
};
