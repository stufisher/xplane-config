// METAR dots on the Leaflet map of the NiceGUI element elementId, from the
// JSON at url: [[lat, lon, kind, METAR], ...]; url null removes them. Kind 0 is
// a hollow dot, only shown from hollowZoom.
window.metarDots = async (elementId, url, colours, hollowZoom) => {
  const element = getElement(elementId);
  const map = element && element.map;
  if (!map) return;
  // Only the last call draws, however long each takes to load
  const call = (map.metarDotsCall = (map.metarDotsCall || 0) + 1);
  let dots = null;
  if (url) {
    const response = await fetch((window.path_prefix || "") + url);
    if (!response.ok) return;
    dots = await response.json();
  }
  if (call !== map.metarDotsCall) return;
  if (map.metarDots) map.metarDots.remove();
  map.metarDots = null;
  if (!dots) return;

  // Above the weather tiles and under the route
  if (!map.getPane("metars")) map.createPane("metars").style.zIndex = 390;
  const renderer = (map.metarRenderer = map.metarRenderer || L.canvas({ pane: "metars" }));
  const hollow = L.layerGroup();
  const filled = L.layerGroup();
  for (const [lat, lon, kind, metar] of dots) {
    const text = document.createElement("span");
    text.textContent = metar;
    L.circleMarker([lat, lon], {
      renderer,
      pane: "metars",
      radius: kind ? 6 : 3,
      color: kind ? "#fff" : "#bbb",
      weight: kind ? 1.5 : 1,
      fillColor: colours[kind],
      fillOpacity: kind ? 1 : 0.6,
    })
      .bindTooltip(text, { direction: "top", className: "metar-tooltip" })
      .addTo(kind ? filled : hollow);
  }
  const group = L.layerGroup([filled]);
  const zoomed = () =>
    map.getZoom() >= hollowZoom ? group.addLayer(hollow) : group.removeLayer(hollow);
  group.on("add", () => map.on("zoomend", zoomed));
  group.on("remove", () => map.off("zoomend", zoomed));
  zoomed();
  map.metarDots = group.addTo(map);
};
