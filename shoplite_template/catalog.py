"""Seed catalog and order history (static, so replays are deterministic)."""

PRODUCTS = [
 {
  "id": "p1",
  "name": "Wool Scarf",
  "price_cents": 4999
 },
 {
  "id": "p2",
  "name": "Leather Boots",
  "price_cents": 1999
 },
 {
  "id": "p3",
  "name": "Rain Jacket",
  "price_cents": 5995
 },
 {
  "id": "p4",
  "name": "Denim Jeans",
  "price_cents": 1199
 },
 {
  "id": "p5",
  "name": "Cotton Tee",
  "price_cents": 990
 },
 {
  "id": "p6",
  "name": "Puffer Vest",
  "price_cents": 1490
 },
 {
  "id": "p7",
  "name": "Knit Beanie",
  "price_cents": 12999
 },
 {
  "id": "p8",
  "name": "Running Shoes",
  "price_cents": 1490
 },
 {
  "id": "p9",
  "name": "Canvas Tote",
  "price_cents": 4999
 },
 {
  "id": "p10",
  "name": "Silk Tie",
  "price_cents": 8999
 },
 {
  "id": "p11",
  "name": "Linen Shirt",
  "price_cents": 990
 },
 {
  "id": "p12",
  "name": "Cargo Pants",
  "price_cents": 12999
 },
 {
  "id": "p13",
  "name": "Fleece Hoodie",
  "price_cents": 2450
 },
 {
  "id": "p14",
  "name": "Ankle Socks",
  "price_cents": 990
 },
 {
  "id": "p15",
  "name": "Leather Belt",
  "price_cents": 1490
 },
 {
  "id": "p16",
  "name": "Sun Hat",
  "price_cents": 5995
 },
 {
  "id": "p17",
  "name": "Chelsea Boots",
  "price_cents": 5995
 },
 {
  "id": "p18",
  "name": "Trench Coat",
  "price_cents": 1490
 },
 {
  "id": "p19",
  "name": "Polo Shirt",
  "price_cents": 2450
 },
 {
  "id": "p20",
  "name": "Track Pants",
  "price_cents": 1490
 },
 {
  "id": "p21",
  "name": "Wool Gloves",
  "price_cents": 12999
 },
 {
  "id": "p22",
  "name": "Bomber Jacket",
  "price_cents": 5995
 },
 {
  "id": "p23",
  "name": "Chino Shorts",
  "price_cents": 990
 },
 {
  "id": "p24",
  "name": "Hiking Boots",
  "price_cents": 8999
 },
 {
  "id": "p25",
  "name": "Rain Boots",
  "price_cents": 1490
 },
 {
  "id": "p26",
  "name": "Down Parka",
  "price_cents": 2450
 },
 {
  "id": "p27",
  "name": "Thermal Leggings",
  "price_cents": 1199
 }
]

ORDERS = [{"id": "o1", "customer": "c1", "lines": [{"id": "p19", "qty": 1}, {"id": "p19", "qty": 3}, {"id": "p13", "qty": 1}, {"id": "p8", "qty": 1}, {"id": "p18", "qty": 1}, {"id": "p10", "qty": 2}]}, {"id": "o2", "customer": "c2", "lines": [{"id": "p18", "qty": 1}, {"id": "p19", "qty": 2}]}, {"id": "o3", "customer": "c3", "lines": [{"id": "p27", "qty": 3}, {"id": "p6", "qty": 1}, {"id": "p19", "qty": 3}, {"id": "p21", "qty": 1}, {"id": "p12", "qty": 1}]}, {"id": "o4", "customer": "c4", "lines": [{"id": "p23", "qty": 1}, {"id": "p19", "qty": 1}, {"id": "p20", "qty": 1}, {"id": "p16", "qty": 3}, {"id": "p18", "qty": 2}]}, {"id": "o5", "customer": "c5", "lines": [{"id": "p15", "qty": 3}, {"id": "p15", "qty": 2}, {"id": "p10", "qty": 1}]}, {"id": "o6", "customer": "c6", "lines": [{"id": "p23", "qty": 1}, {"id": "p3", "qty": 3}]}, {"id": "o7", "customer": "c1", "lines": [{"id": "p17", "qty": 2}, {"id": "p11", "qty": 3}, {"id": "p15", "qty": 2}]}, {"id": "o8", "customer": "c2", "lines": [{"id": "p3", "qty": 1}, {"id": "p17", "qty": 2}, {"id": "p6", "qty": 2}, {"id": "p5", "qty": 2}, {"id": "p14", "qty": 1}]}, {"id": "o9", "customer": "c3", "lines": [{"id": "p3", "qty": 3}, {"id": "p19", "qty": 2}, {"id": "p11", "qty": 3}, {"id": "p12", "qty": 3}, {"id": "p16", "qty": 3}, {"id": "p26", "qty": 2}]}, {"id": "o10", "customer": "c4", "lines": [{"id": "p27", "qty": 1}]}, {"id": "o11", "customer": "c5", "lines": [{"id": "p16", "qty": 3}, {"id": "p22", "qty": 1}, {"id": "p2", "qty": 3}]}, {"id": "o12", "customer": "c6", "lines": [{"id": "p10", "qty": 3}, {"id": "p19", "qty": 3}, {"id": "p27", "qty": 2}, {"id": "p10", "qty": 3}, {"id": "p13", "qty": 3}, {"id": "p12", "qty": 1}]}, {"id": "o13", "customer": "c1", "lines": [{"id": "p12", "qty": 1}, {"id": "p20", "qty": 1}, {"id": "p16", "qty": 1}, {"id": "p7", "qty": 2}]}, {"id": "o14", "customer": "c2", "lines": [{"id": "p24", "qty": 1}, {"id": "p13", "qty": 2}]}, {"id": "o15", "customer": "c3", "lines": [{"id": "p3", "qty": 1}, {"id": "p15", "qty": 2}, {"id": "p18", "qty": 2}, {"id": "p5", "qty": 2}]}, {"id": "o16", "customer": "c4", "lines": [{"id": "p9", "qty": 3}, {"id": "p14", "qty": 2}, {"id": "p22", "qty": 2}, {"id": "p8", "qty": 1}, {"id": "p3", "qty": 1}]}, {"id": "o17", "customer": "c5", "lines": [{"id": "p8", "qty": 3}, {"id": "p8", "qty": 1}]}, {"id": "o18", "customer": "c6", "lines": [{"id": "p27", "qty": 3}, {"id": "p6", "qty": 2}, {"id": "p10", "qty": 1}, {"id": "p5", "qty": 2}]}, {"id": "o19", "customer": "c1", "lines": [{"id": "p12", "qty": 3}, {"id": "p19", "qty": 2}, {"id": "p5", "qty": 3}, {"id": "p17", "qty": 3}, {"id": "p21", "qty": 3}]}, {"id": "o20", "customer": "c2", "lines": [{"id": "p2", "qty": 2}, {"id": "p25", "qty": 3}, {"id": "p26", "qty": 3}, {"id": "p13", "qty": 2}, {"id": "p13", "qty": 2}, {"id": "p4", "qty": 2}]}, {"id": "o21", "customer": "c3", "lines": [{"id": "p13", "qty": 1}, {"id": "p7", "qty": 1}, {"id": "p7", "qty": 2}, {"id": "p6", "qty": 1}, {"id": "p11", "qty": 3}, {"id": "p2", "qty": 1}]}, {"id": "o22", "customer": "c4", "lines": [{"id": "p19", "qty": 1}]}, {"id": "o23", "customer": "c5", "lines": [{"id": "p4", "qty": 2}, {"id": "p20", "qty": 1}, {"id": "p3", "qty": 1}, {"id": "p20", "qty": 2}, {"id": "p5", "qty": 3}]}, {"id": "o24", "customer": "c6", "lines": [{"id": "p12", "qty": 3}, {"id": "p12", "qty": 2}, {"id": "p4", "qty": 1}]}, {"id": "o25", "customer": "c1", "lines": [{"id": "p15", "qty": 2}, {"id": "p16", "qty": 2}, {"id": "p3", "qty": 1}, {"id": "p4", "qty": 3}]}, {"id": "o26", "customer": "c2", "lines": [{"id": "p24", "qty": 2}, {"id": "p16", "qty": 3}, {"id": "p6", "qty": 3}]}, {"id": "o27", "customer": "c3", "lines": [{"id": "p7", "qty": 3}]}, {"id": "o28", "customer": "c4", "lines": [{"id": "p5", "qty": 3}, {"id": "p18", "qty": 1}, {"id": "p25", "qty": 3}]}, {"id": "o29", "customer": "c5", "lines": [{"id": "p21", "qty": 1}, {"id": "p23", "qty": 2}, {"id": "p17", "qty": 2}]}, {"id": "o30", "customer": "c6", "lines": [{"id": "p12", "qty": 1}, {"id": "p18", "qty": 3}]}, {"id": "o31", "customer": "c1", "lines": [{"id": "p11", "qty": 3}, {"id": "p8", "qty": 3}, {"id": "p26", "qty": 1}, {"id": "p26", "qty": 1}, {"id": "p27", "qty": 2}]}, {"id": "o32", "customer": "c2", "lines": [{"id": "p26", "qty": 1}, {"id": "p7", "qty": 3}, {"id": "p16", "qty": 2}, {"id": "p24", "qty": 1}, {"id": "p1", "qty": 2}, {"id": "p16", "qty": 2}]}, {"id": "o33", "customer": "c3", "lines": [{"id": "p23", "qty": 3}, {"id": "p12", "qty": 2}]}, {"id": "o34", "customer": "c4", "lines": [{"id": "p12", "qty": 2}, {"id": "p3", "qty": 1}, {"id": "p4", "qty": 1}, {"id": "p16", "qty": 1}, {"id": "p11", "qty": 1}, {"id": "p16", "qty": 3}]}, {"id": "o35", "customer": "c5", "lines": [{"id": "p27", "qty": 1}, {"id": "p16", "qty": 3}, {"id": "p12", "qty": 3}, {"id": "p3", "qty": 3}, {"id": "p4", "qty": 2}]}, {"id": "o36", "customer": "c6", "lines": [{"id": "p25", "qty": 1}, {"id": "p16", "qty": 1}, {"id": "p14", "qty": 3}, {"id": "p11", "qty": 1}, {"id": "p26", "qty": 3}, {"id": "p13", "qty": 2}]}, {"id": "o37", "customer": "c1", "lines": [{"id": "p24", "qty": 1}, {"id": "p24", "qty": 1}, {"id": "p6", "qty": 1}, {"id": "p1", "qty": 1}]}, {"id": "o38", "customer": "c2", "lines": [{"id": "p15", "qty": 3}, {"id": "p5", "qty": 3}, {"id": "p27", "qty": 3}, {"id": "p16", "qty": 3}, {"id": "p12", "qty": 1}]}, {"id": "o39", "customer": "c3", "lines": [{"id": "p18", "qty": 1}, {"id": "p1", "qty": 1}, {"id": "p26", "qty": 3}, {"id": "p21", "qty": 1}, {"id": "p17", "qty": 3}]}, {"id": "o40", "customer": "c4", "lines": [{"id": "p14", "qty": 1}, {"id": "p27", "qty": 1}]}]
