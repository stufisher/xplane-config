// Shaker electronics box: ESP32 DevKit + Pimoroni pHAT DAC + XL7015 buck,
// taped on top of the AIYIMA A07 MAX amp. Boards lie flat on the floor with
// their header pins up; the power and audio cables drop into slots in the
// back wall from above, so nothing needs desoldering.
// part = "base" | "lid" (print orientations), "lid_assembled", "boards", "amp"
// (viewer stand-ins), "all" (preview).
// Units: mm. Origin at the base's outer front-left bottom corner, front = y 0.

part = "all";

/* [Amp (measured top)] */
amp_l = 135;
amp_w = 100;
amp_h = 30;

/* [Box] */
wall     = 2.0;
floor_t  = 2.0;
lid_t    = 2.0;
in_h     = 22;    // floor to lid underside: 1.6 PCB + 17 header and dupont + soft wire bend
corner_r = 3;
clr      = 0.5;   // per-side clearance around each board
rim_h    = 2;     // locating rim around each board
rim_t    = 1.2;
gap      = 4;     // between boards

/* [Boards (MEASURE)] */
phat_l = 65;      // Pi pHAT format
phat_w = 30;
esp_l  = 52;      // 30-pin DOIT DevKit V1
esp_w  = 28.5;
buck_l = 44;      // lies front to back
buck_w = 16;
buck_h = 12;      // tallest part, for the stand-in only

/* [Cables, back wall] */
audio_d = 5;      // RCA cable
audio_x = -1;     // slot centre, inner x; -1 = next to the power slot
cable_gap = 6;    // wall left between the two slots
power_d = 5;      // DC cable to the buck
power_x = -1;     // slot centre, inner x; -1 = behind the buck
cable_top = 1.5;  // cable top below the wall's top edge; the lid tongue fills this
squeeze = 0.5;    // lid tongue presses this far onto each cable

/* [Lid] */
boss_d      = 7;
// oval M3 self-tap hole (x, y): the thread cuts the narrow sides, the wide
// sides give the displaced plastic room so the post doesn't split
boss_hole = [2.8, 3.4];
lid_hole_d  = 3.4;
lid_head_d  = 6.2;   // M3 countersunk head
lid_lip     = 2;
lid_clr     = 0.3;
vent_w      = 2;
vent_l      = 14;

// Layout (inner coords): ESP front-left, pHAT back-left, buck down the right
fp = clr + rim_t;                 // board footprint offset from its rim's outer edge
esp_x  = boss_d;
esp_y  = 1;
phat_x = boss_d;
phat_y = esp_y + esp_w + 2*fp + gap;
in_w = phat_y + phat_w + 2*fp + 1;
buck_x = max(esp_x + esp_l, phat_x + phat_l) + 2*fp + gap;
buck_y = (in_w - buck_l - 2*fp) / 2;   // centred, clear of the corner bosses
in_l = buck_x + buck_w + 2*fp + 1;
power_cx = power_x < 0 ? buck_x + fp + buck_w/2 : power_x;
audio_cx = audio_x < 0 ? power_cx - power_d/2 - cable_gap - audio_d/2 : audio_x;
out_l = in_l + 2*wall;
out_w = in_w + 2*wall;
out_h = floor_t + in_h;

$fn = 48;

assert(buck_y >= boss_d || buck_x + buck_w + 2*fp <= in_l - boss_d, "buck hits a corner boss");
assert(out_l <= amp_l && out_w <= amp_w, "box overhangs the amp top");

module rrect(l, w, r) {
    translate([r, r]) offset(r) square([l - 2*r, w - 2*r]);
}

// inner coords → outer
module at_in(x, y, z = floor_t) { translate([wall + x, wall + y, z]) children(); }

// boss centres sit slightly into the corner so the bosses fuse with the walls
bc = boss_d/2 - 0.5;
boss_pos = [[bc, bc], [in_l - bc, bc], [bc, in_w - bc], [in_l - bc, in_w - bc]];

cables = [[audio_cx, audio_d], [power_cx, power_d]];

// Rails along the long edges of an l x w board, outer corner at the origin;
// the short ends stay open so a longer board still fits
module rim(l, w) {
    if (l >= w)
        for (y = [0, w + 2*clr + rim_t]) translate([0, y, 0]) cube([l + 2*fp, rim_t, rim_h]);
    else
        for (x = [0, l + 2*clr + rim_t]) translate([x, 0, 0]) cube([rim_t, w + 2*fp, rim_h]);
}

function cable_cz(d) = out_h - cable_top - d/2;

// Slot through the back wall from the top edge down to the cable
module cable_slot(x, d) {
    translate([wall + x, out_w - wall - 1, cable_cz(d)]) {
        rotate([-90, 0, 0]) cylinder(d = d, h = wall + 2);
        translate([-d/2, 0, 0]) cube([d, wall + 2, out_h]);
    }
}

module base() {
    difference() {
        union() {
            difference() {
                linear_extrude(out_h) rrect(out_l, out_w, corner_r);
                translate([wall, wall, floor_t]) linear_extrude(out_h) rrect(in_l, in_w, corner_r - wall + 0.5);
            }
            for (p = boss_pos) at_in(p[0], p[1], 0) cylinder(d = boss_d, h = out_h);
            at_in(esp_x, esp_y)   rim(esp_l, esp_w);
            at_in(buck_x, buck_y) rim(buck_w, buck_l);
            at_in(phat_x, phat_y) rim(phat_l, phat_w);
        }
        for (p = boss_pos) at_in(p[0], p[1], floor_t + 2)
            scale([boss_hole[0] / boss_hole[1], 1, 1]) cylinder(d = boss_hole[1], h = out_h);
        for (c = cables) cable_slot(c[0], c[1]);
    }
}

// Lid in assembled position: plate on the walls, lip inside, a tongue in
// each cable slot that holds the cable down
module lid_assembled() {
    tongue_clr = 0.2;
    translate([0, 0, out_h]) difference() {
        union() {
            linear_extrude(lid_t) rrect(out_l, out_w, corner_r);
            translate([0, 0, -lid_lip]) difference() {
                translate([wall + lid_clr, wall + lid_clr, 0])
                    cube([in_l - 2*lid_clr, in_w - 2*lid_clr, lid_lip]);
                translate([wall + lid_clr + 1.2, wall + lid_clr + 1.2, -1])
                    cube([in_l - 2*lid_clr - 2.4, in_w - 2*lid_clr - 2.4, lid_lip + 2]);
                for (p = boss_pos) at_in(p[0], p[1], -1) cylinder(d = boss_d + 2*lid_clr + 2.4, h = lid_lip + 2);
                // lip gaps where the cables come in
                for (c = cables) translate([wall + c[0] - c[1]/2 - 1, out_w - wall - 3, -1]) cube([c[1] + 2, 3, lid_lip + 2]);
            }
            for (c = cables) {
                tongue_bot = cable_cz(c[1]) + c[1]/2 - squeeze;
                translate([wall + c[0] - c[1]/2 + tongue_clr, out_w - wall, tongue_bot - out_h])
                    cube([c[1] - 2*tongue_clr, wall, out_h - tongue_bot]);
            }
        }
        for (p = boss_pos) at_in(p[0], p[1], -lid_lip - 1) {
            cylinder(d = lid_hole_d, h = lid_t + lid_lip + 2);
            // 90° countersink: a 45° slope, printable top-face-down without supports
            cs = (lid_head_d - lid_hole_d) / 2;
            translate([0, 0, lid_lip + 1 + lid_t - cs]) cylinder(d1 = lid_hole_d, d2 = lid_head_d, h = cs);
            translate([0, 0, lid_lip + 1 + lid_t - 0.01]) cylinder(d = lid_head_d, h = 1);
        }
        // vents over the buck and the ESP
        // [centre x, centre y, slots each side of centre]
        for (c = [[buck_x + fp + buck_w/2, buck_y + fp + buck_l/2, 1], [esp_x + fp + esp_l/2, esp_y + fp + esp_w/2, 3]])
            for (i = [-c[2]:c[2]]) at_in(c[0] + i * 2*vent_w - vent_w/2, c[1] - vent_l/2, -1)
                cube([vent_w, vent_l, lid_t + 2]);
    }
}

// Lid flipped for printing, top face on the bed
module lid() {
    translate([0, out_w, out_h + lid_t]) rotate([180, 0, 0]) lid_assembled();
}

// Board stand-ins for the viewer: pins up
module boards() {
    at_in(phat_x + fp, phat_y + fp) {
        cube([phat_l, phat_w, 1.6]);
        translate([7, 0.5, 1.6]) cube([51, 5, 8.5]);                                  // header
    }
    at_in(esp_x + fp, esp_y + fp) {
        cube([esp_l, esp_w, 1.6]);
        translate([12, 6, 1.6]) cube([18, 16, 3.2]);                                  // module can
        for (y = [0.5, esp_w - 3]) translate([4, y, 1.6]) cube([38, 2.5, 8.5]);      // pin rows
    }
    at_in(buck_x + fp, buck_y + fp) {
        cube([buck_w, buck_l, 1.6]);
        translate([buck_w/2 - 6, buck_l/2 - 6, 1.6]) cube([12, 12, buck_h - 1.6]);   // inductor
    }
    for (c = cables) translate([wall + c[0], out_w - wall - 15, cable_cz(c[1])])
        rotate([-90, 0, 0]) cylinder(d = c[1], h = 30);
}

module amp() {
    translate([(out_l - amp_l)/2, (out_w - amp_w)/2, -amp_h]) cube([amp_l, amp_w, amp_h]);
}

if (part == "base") base();
else if (part == "lid") lid();
else if (part == "lid_assembled") lid_assembled();
else if (part == "boards") boards();
else if (part == "amp") amp();
else { base(); boards(); %lid_assembled(); %amp(); }

echo(BOX = [out_l, out_w, out_h + lid_t]);
