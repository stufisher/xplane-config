// Wind along the route on the Leaflet map of the NiceGUI element elementId, over the
// route line: pieces are [[lat, lon], [lat, lon], colour, text]; none removes it
window.routeWind = (elementId, pieces) => {
  const element = getElement(elementId);
  const map = element && element.map;
  if (!map) return;
  if (map.routeWind) map.routeWind.remove();
  map.routeWind = null;
  if (!pieces.length) return;

  // Above the route line and under its fixes and the aircraft
  if (!map.getPane("routewind")) map.createPane("routewind").style.zIndex = 450;
  const renderer = (map.routeWindRenderer = map.routeWindRenderer || L.svg({ pane: "routewind" }));
  const style = { renderer, pane: "routewind", lineCap: "butt" };
  // A white edge, broken where the pieces don't follow on
  const lines = [];
  for (const [from, to] of pieces) {
    const line = lines[lines.length - 1];
    const end = line && line[line.length - 1];
    if (end && end[0] === from[0] && end[1] === from[1]) line.push(to);
    else lines.push([from, to]);
  }
  const group = L.layerGroup([
    L.polyline(lines, { ...style, color: "#fff", weight: 8, interactive: false }),
  ]);
  for (const [from, to, colour, text] of pieces) {
    L.polyline([from, to], { ...style, color: colour, weight: 5 })
      .bindTooltip(text, { sticky: true, direction: "top", className: "map-tooltip" })
      .addTo(group);
  }
  map.routeWind = group.addTo(map);
};
