// METAR dots on the Leaflet map of the NiceGUI element elementId, from the
// JSON at url: [[lat, lon, kind, METAR, ICAO, size, scheduled], ...]; url null
// removes them. Kind 0 is a hollow dot and -1, for no METAR, a fainter one, both
// only shown from hollowZoom. A click on a dot emits clickEvent with its ICAO,
// unless null. Only airports of the sizes given are drawn, any when empty, and
// with scheduledOnly those with scheduled services.
window.metarDots = async (
  elementId,
  url,
  colours,
  hollowZoom,
  clickEvent,
  sizes,
  scheduledOnly,
) => {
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
  // The small dots need a margin to be hit with a finger
  const renderer = (map.metarRenderer =
    map.metarRenderer || L.canvas({ pane: "metars", tolerance: 8 }));
  const hollow = L.layerGroup();
  const filled = L.layerGroup();
  for (const [lat, lon, kind, metar, icao, size, scheduled] of dots) {
    if (sizes.length && !sizes.includes(size)) continue;
    if (scheduledOnly && !scheduled) continue;
    const text = document.createElement("span");
    text.textContent = metar;
    const dot = L.circleMarker([lat, lon], {
      renderer,
      pane: "metars",
      radius: kind > 0 ? 6 : 3,
      color: kind > 0 ? "#fff" : "#bbb",
      opacity: kind < 0 ? 0.45 : 1,
      weight: kind > 0 ? 1.5 : 1,
      fillColor: colours[Math.max(kind, 0)],
      fillOpacity: kind > 0 ? 1 : kind < 0 ? 0.2 : 0.6,
    })
      .bindTooltip(text, { direction: "top", className: "map-tooltip" })
      .addTo(kind > 0 ? filled : hollow);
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

// Open an airport's popup on the map of the NiceGUI element elementId, with a
// spinner while its html is null. Its html goes in that popup, and nowhere once
// it is closed or another airport's is open.
window.metarPopup = (elementId, icao, lat, lon, html) => {
  const element = getElement(elementId);
  const map = element && element.map;
  if (!map) return;
  if (html === null) {
    map.metarPopup = L.popup({ className: "metar-popup", maxWidth: 320 })
      .setLatLng([lat, lon])
      .setContent('<div class="metar-loading"></div>')
      .openOn(map);
    map.metarPopup.icao = icao;
  } else if (map.metarPopup?.icao === icao && map.hasLayer(map.metarPopup)) {
    map.metarPopup.setContent(html);
  }
};
