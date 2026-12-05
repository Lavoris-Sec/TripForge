const mapContainer = document.getElementById("trip-map");
const errorMessage = document.getElementById("trip-map-error");

if (mapContainer && window.L) {
    const data = JSON.parse(document.getElementById("trip-map-data").textContent);
    const map = L.map(mapContainer);
    const coordinates = data.line.map(([longitude, latitude]) => [latitude, longitude]);
    const bounds = L.latLngBounds(coordinates);
    for (const {point: [longitude, latitude]} of data.markers) {
        bounds.extend([latitude, longitude]);
    }
    const destinationInput = document.getElementById("id_destination_latitude");
    // Set the view before mounting vector layers inside feature groups.
    if (data.editable && data.center && !destinationInput?.value) {
        map.setView([data.center[1], data.center[0]], 13);
    } else if (bounds.isValid()) {
        map.fitBounds(bounds, {padding: [24, 24], maxZoom: 15});
    } else if (data.center) {
        map.setView([data.center[1], data.center[0]], 13);
    }
    const tiles = L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
        maxZoom: 19,
        attribution: '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
    });
    tiles.on("tileerror", () => { errorMessage.hidden = false; });
    tiles.addTo(map);
    const kinds = {
        housing: {label: "Жильё", color: "#995217", layer: L.featureGroup().addTo(map)},
        place: {label: "Достопримечательности", color: "#235c91", layer: L.featureGroup().addTo(map)},
    };
    for (const {name, point: [longitude, latitude], kind} of data.markers) {
        const label = document.createElement("span");
        const group = Object.hasOwn(kinds, kind) ? kinds[kind] : null;
        label.textContent = group ? group.label + " · " + name : name;
        const coordinate = [latitude, longitude];
        if (group) {
            L.circleMarker(coordinate, {radius: 8, color: group.color, weight: 3, fillOpacity: 0.75})
                .bindPopup(label).addTo(group.layer);
        } else {
            L.marker(coordinate).bindPopup(label).addTo(map);
        }
    }
    const overlays = Object.fromEntries(Object.values(kinds).filter(group => group.layer.getLayers().length)
        .map(group => [group.label, group.layer]));
    if (Object.keys(overlays).length) {
        L.control.layers(null, overlays, {collapsed: false}).addTo(map);
        const local = L.latLngBounds([]);
        for (const group of Object.values(kinds)) {
            if (group.layer.getLayers().length) local.extend(group.layer.getBounds());
        }
        const focus = document.createElement("button");
        focus.type = "button";
        focus.className = "link-button";
        focus.textContent = "Приблизить жильё и места";
        focus.addEventListener("click", () => map.fitBounds(local, {padding: [24, 24], maxZoom: 15}));
        mapContainer.after(focus);
    }
    if (coordinates.length) {
        L.polyline(coordinates, {color: "#006451"}).addTo(map);
    }
    if (data.editable) {
        const role = document.getElementById("map-point-role");
        const status = document.getElementById("map-point-status");
        const selected = {};
        map.on("click", ({latlng}) => {
            const latitude = document.getElementById(`id_${role.value}_latitude`);
            const longitude = document.getElementById(`id_${role.value}_longitude`);
            latitude.value = latlng.lat.toFixed(6);
            longitude.value = latlng.lng.toFixed(6);
            if (selected[role.value]) selected[role.value].setLatLng(latlng);
            else selected[role.value] = L.marker(latlng, {opacity: 0.75}).addTo(map);
            status.textContent = "Точка выбрана. Сохраните параметры маршрута.";
        });
    }
} else if (mapContainer) {
    mapContainer.hidden = true;
    errorMessage.hidden = false;
}
