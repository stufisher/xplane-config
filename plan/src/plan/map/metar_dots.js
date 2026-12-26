// METAR dots on the Leaflet map of the NiceGUI element elementId, from the
// JSON at url: [[lat, lon, kind, METAR, ICAO], ...]; url null removes them. Kind 0 is
// a hollow dot, only shown from hollowZoom. A click on a dot emits clickEvent
// with its ICAO, unless null.
window.metarDots = async (elementId, url, colours, hollowZoom, clickEvent) => {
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
  for (const [lat, lon, kind, metar, icao] of dots) {
    const text = document.createElement("span");
    text.textContent = metar;
    const dot = L.circleMarker([lat, lon], {
      renderer,
      pane: "metars",
      radius: kind ? 6 : 3,
      color: kind ? "#fff" : "#bbb",
      weight: kind ? 1.5 : 1,
      fillColor: colours[kind],
      fillOpacity: kind ? 1 : 0.6,
    })
      .bindTooltip(text, { direction: "top", className: "map-tooltip" })
      .addTo(kind ? filled : hollow);
    if (clickEvent) dot.on("click", () => emitEvent(clickEvent, icao));
  }
  const group = L.layerGroup([filled]);
  const zoomed = () =>
    map.getZoom() >= hollowZoom ? group.addLayer(hollow) : group.removeLayer(hollow);
  group.on("add", () => map.on("zoomend", zoomed));
  group.on("remove", () => map.off("zoomend", zoomed));
  zoomed();
  map.metarDots = group.addTo(map);
};

// Open a popup of html on the map of the NiceGUI element elementId.
window.metarPopup = (elementId, lat, lon, html) => {
  const element = getElement(elementId);
  if (!element || !element.map) return;
  L.popup({ className: "metar-popup", maxWidth: 320 })
    .setLatLng([lat, lon])
    .setContent(html)
    .openOn(element.map);
};
