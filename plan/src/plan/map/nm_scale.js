// Scale bar in nautical miles, for the middle of the map, above the credits of
// the Leaflet map of the NiceGUI element elementId
window.nmScale = (elementId) => {
  const element = getElement(elementId);
  const map = element && element.map;
  if (!map || map.nmScale) return;
  // Leaflet's own scale only has metres and feet
  const NmScale = L.Control.Scale.extend({
    _addScales(options, className, container) {
      this._nmScale = L.DomUtil.create("div", className, container);
    },
    _updateScales(maxMetres) {
      if (!maxMetres) return;
      const max = maxMetres / 1852;
      // The longest 1, 2 or 5 times a power of ten that fits
      const power = Math.floor(Math.log10(max));
      const digit = [5, 2, 1].find((d) => d * 10 ** power <= max) || 1;
      const nm = digit * 10 ** power;
      const text = nm.toFixed(Math.max(0, -power));
      this._updateScale(this._nmScale, `${text} nm`, nm / max);
    },
  });
  map.nmScale = new NmScale({ position: "bottomright" }).addTo(map);
};
