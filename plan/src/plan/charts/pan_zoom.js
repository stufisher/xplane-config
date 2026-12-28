// Zoom and pan for an SVG in the element hostId by changing its viewBox:
// wheel zooms about the cursor and pinch about the fingers, drag pans,
// double-click resets. It waits for the element, which arrives after the
// call that creates it.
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
    let frame = null;
    const draw = () => {
      cancelAnimationFrame(frame);
      frame = null;
      svg.setAttribute("viewBox", view.join(" "));
    };
    // Once a frame at most, as a chart is slow to draw and each finger sends
    // its own moves
    const show = () => { frame ??= requestAnimationFrame(draw); };
    // A view width within the zoom limits
    const limit = (w) => Math.min(full[2], Math.max(full[2] / 20, w));
    // Screen point to chart units, through the given or current transform
    const toChart = (e, matrix) => {
      const p = svg.createSVGPoint();
      p.x = e.clientX;
      p.y = e.clientY;
      return p.matrixTransform((matrix || svg.getScreenCTM()).inverse());
    };
    svg.addEventListener("wheel", (e) => {
      e.preventDefault();
      draw();
      const p = toChart(e);
      const w = limit(view[2] * (e.deltaY < 0 ? 0.85 : 1 / 0.85));
      const k = w / view[2];
      view = [p.x - (p.x - view[0]) * k, p.y - (p.y - view[1]) * k, w, view[3] * k];
      show();
    }, { passive: false });
    // One pointer pans; two also zoom about their midpoint. Any change of
    // pointers starts a new gesture from the view as it is
    const pointers = new Map();
    let gesture = null;
    // The pointers' midpoint and, for two, how far apart they are, in px
    const grip = () => {
      const [a, b = a] = [...pointers.values()];
      return {
        clientX: (a.clientX + b.clientX) / 2,
        clientY: (a.clientY + b.clientY) / 2,
        apart: Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY),
      };
    };
    const begin = () => {
      svg.classList.toggle("dragging", pointers.size > 0);
      gesture = null;
      if (!pointers.size) return;
      // The transform below has to be the current view's
      draw();
      const matrix = svg.getScreenCTM(), at = grip();
      gesture = { matrix, start: toChart(at, matrix), apart: at.apart, view: view.slice() };
    };
    svg.addEventListener("pointerdown", (e) => {
      e.preventDefault();
      // The first finger down, so any other still held was lifted unseen
      if (e.isPrimary) pointers.clear();
      if (pointers.size === 2) return;
      pointers.set(e.pointerId, e);
      svg.setPointerCapture(e.pointerId);
      begin();
    });
    svg.addEventListener("pointermove", (e) => {
      if (!pointers.has(e.pointerId)) return;
      pointers.set(e.pointerId, e);
      const at = grip(), p = toChart(at, gesture.matrix), from = gesture.view;
      const wanted = gesture.apart && at.apart ? from[2] * gesture.apart / at.apart : from[2];
      const w = limit(wanted);
      const k = w / from[2];
      // The chart point first under the midpoint stays under it
      view = [
        gesture.start.x - (p.x - from[0]) * k,
        gesture.start.y - (p.y - from[1]) * k,
        w,
        from[3] * k,
      ];
      // At a zoom limit, start again so reversing the pinch responds at once
      if (w !== wanted) begin();
      else show();
    });
    const stop = (e) => { if (pointers.delete(e.pointerId)) begin(); };
    svg.addEventListener("pointerup", stop);
    svg.addEventListener("pointercancel", stop);
    svg.addEventListener("lostpointercapture", stop);
    // Safari can zoom the page on a pinch despite touch-action
    svg.addEventListener("touchmove", (e) => e.preventDefault(), { passive: false });
    // A held finger doesn't open the chart's tooltip
    svg.addEventListener("touchstart", (e) => e.stopPropagation(), { passive: true });
    svg.addEventListener("dblclick", () => { view = full.slice(); show(); });
  };
  start();
};
