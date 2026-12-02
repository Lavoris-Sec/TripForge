const mapContainer = document.getElementById("trip-map");
const errorMessage = document.getElementById("trip-map-error");

if (mapContainer && window.L) {
    const data = JSON.parse(document.getElementById("trip-map-data").textContent);
    const map = L.map(mapContainer);
    const bounds = L.latLngBounds([]);
    const tiles = L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
        maxZoom: 19,
        attribution: '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
    });
    tiles.on("tileerror", () => { errorMessage.hidden = false; });
    tiles.addTo(map);
    for (const {name, point: [longitude, latitude]} of data.markers) {
        const label = document.createElement("span");
        label.textContent = name;
        const coordinate = [latitude, longitude];
        L.marker(coordinate).bindPopup(label).addTo(map);
        bounds.extend(coordinate);
    }
    if (data.line.length) {
        const coordinates = data.line.map(([longitude, latitude]) => [latitude, longitude]);
        const route = L.polyline(coordinates, {color: "#006451"}).addTo(map);
        bounds.extend(route.getBounds());
    }
    map.fitBounds(bounds, {padding: [24, 24], maxZoom: 15});
} else if (mapContainer) {
    mapContainer.hidden = true;
    errorMessage.hidden = false;
}
