// Mean Well PSU box: open-frame PCB on standoffs, fused/switched IEC inlet
// in the left end wall with its body in a bay beside the PCB's short side,
// DC cable out through a slot at the right end of the back wall (clamped by
// the lid).
// part = "base" | "lid" (print orientations), "lid_assembled", "psu", "iec"
// (viewer stand-ins), "all" (preview).
// Units: mm. Origin at the box's outer front-left bottom corner, front = y 0,
// length along x.

part = "all";

/* [PSU (MEASURE holes)] */
pcb_l = 107;
pcb_w = 61;
psu_h = 30;          // PCB underside to tallest part
standoff_h = 6;      // solder side clearance
// mounting holes from the PCB's front-left corner
pcb_holes = [[3.5, 3.5], [pcb_l - 3.5, 3.5], [3.5, pcb_w - 3.5], [pcb_l - 3.5, pcb_w - 3.5]];

/* [IEC inlet] */
iec_cut = [59, 29];  // panel cutout, horizontal x vertical
iec_clr = 0.5;       // added to the cutout on each side
iec_screw = 40;      // screw spacing, across the cutout's short side
iec_screw_d = 3.4;   // M3 clearance, nut inside
iec_depth = 40;      // body behind the panel, terminals included
iec_slack = 8;       // room for the spade connectors to bend
iec_flange = [66, 50]; // width, height; stand-in only

/* [Box] */
wall     = 2.5;
floor_t  = 2.5;
lid_t    = 2.5;
corner_r = 3;
clr      = 0.5;      // per side around the PCB
top_gap  = 3;        // PSU top to lid lip

/* [DC cable, back wall] */
dc_d = 6;
dc_x = -1;           // slot centre, inner x; -1 = right end, clear of the boss
cable_top = 1.5;     // cable top below the wall's top edge; the lid tongue fills this
squeeze = 0.5;       // lid tongue presses this far onto the cable

/* [Lid] */
boss_d    = 7;
// oval M3 self-tap hole (x, y): the thread cuts the narrow sides, the wide
// sides give the displaced plastic room so the post doesn't split
boss_hole = [2.8, 3.4];
lid_hole_d = 3.4;
lid_head_d = 6.2;    // M3 countersunk head
lid_lip   = 2;
lid_clr   = 0.3;

/* [Vents] */
vent_w = 2;
vent_l = 20;         // lid slots, across the box
vent_h = 10;         // side wall slots
vent_pitch = 5;

nut_r = 3.5;         // M3 nut corner radius plus a little

// boss centres sit slightly into the corner so the bosses fuse with the walls
bc = boss_d/2 - 0.5;
boss_reach = bc + boss_d/2;      // boss edge from the inner wall face

bay  = iec_depth + iec_slack;
in_l = bay + pcb_l + 2*clr;
// PCB fits between the corner bosses, and so does the IEC body
in_w = max(pcb_w + 2*(boss_reach + clr), iec_cut[0] + 2*(iec_clr + boss_reach + 0.5));
in_h = max(standoff_h + psu_h + top_gap,
           iec_screw + 2*nut_r + lid_lip + 1);
out_l = in_l + 2*wall;
out_w = in_w + 2*wall;
out_h = floor_t + in_h;
pcb_x = bay + clr;   // inner coords of the PCB corner
pcb_y = (in_w - pcb_w) / 2;
iec_cy = out_w / 2;
iec_cz = floor_t + (in_h - lid_lip) / 2;
dc_cx = dc_x < 0 ? in_l - boss_reach - 2 - dc_d/2 : dc_x;
boss_pos = [[bc, bc], [in_l - bc, bc], [bc, in_w - bc], [in_l - bc, in_w - bc]];

$fn = 48;

assert(iec_cut[0] + 2*iec_clr <= in_w, "IEC cutout wider than the box");
assert(iec_cz + iec_screw/2 + nut_r <= out_h - lid_lip, "IEC top nut hits the lid lip");

module rrect(l, w, r) {
    translate([r, r]) offset(r) square([l - 2*r, w - 2*r]);
}

module at_in(x, y, z = floor_t) { translate([wall + x, wall + y, z]) children(); }

function cable_cz() = out_h - cable_top - dc_d/2;

module dc_slot() {
    translate([wall + dc_cx, out_w - wall - 1, cable_cz()]) {
        rotate([-90, 0, 0]) cylinder(d = dc_d, h = wall + 2);
        translate([-dc_d/2, 0, 0]) cube([dc_d, wall + 2, out_h]);
    }
}

module iec_cutout() {
    translate([-1, iec_cy, iec_cz]) {
        translate([0, -iec_cut[0]/2 - iec_clr, -iec_cut[1]/2 - iec_clr]) cube([wall + 2, iec_cut[0] + 2*iec_clr, iec_cut[1] + 2*iec_clr]);
        for (s = [-1, 1]) translate([0, 0, s * iec_screw/2]) rotate([0, 90, 0]) cylinder(d = iec_screw_d, h = wall + 2);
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
            for (h = pcb_holes) at_in(pcb_x + h[0], pcb_y + h[1], 0) cylinder(d = 7, h = floor_t + standoff_h);
        }
        for (h = pcb_holes) at_in(pcb_x + h[0], pcb_y + h[1], floor_t + 1)
            scale([boss_hole[0] / boss_hole[1], 1, 1]) cylinder(d = boss_hole[1], h = out_h);
        for (p = boss_pos) at_in(p[0], p[1], floor_t + 2)
            scale([boss_hole[0] / boss_hole[1], 1, 1]) cylinder(d = boss_hole[1], h = out_h);
        iec_cutout();
        dc_slot();
        // low slots on both long walls along the PCB: cool air in, out through the lid
        for (x = [pcb_x + 8 : vent_pitch : pcb_x + pcb_l - 8], y = [-1, out_w - wall - 1])
            translate([wall + x - vent_w/2, y, floor_t + 2]) cube([vent_w, wall + 2, vent_h]);
    }
}

// Lid in assembled position: plate on the walls, lip inside, a
// tongue in the DC slot that holds the cable down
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
                // lip gap at the cable
                translate([wall + dc_cx - dc_d/2 - 1, out_w - wall - 3, -1]) cube([dc_d + 2, 3, lid_lip + 2]);
            }
            tongue_bot = cable_cz() + dc_d/2 - squeeze;
            translate([wall + dc_cx - dc_d/2 + tongue_clr, out_w - wall, tongue_bot - out_h])
                cube([dc_d - 2*tongue_clr, wall, out_h - tongue_bot]);
        }
        for (p = boss_pos) at_in(p[0], p[1], -lid_lip - 1) {
            cylinder(d = lid_hole_d, h = lid_t + lid_lip + 2);
            // 90° countersink: a 45° slope, printable top-face-down without supports
            cs = (lid_head_d - lid_hole_d) / 2;
            translate([0, 0, lid_lip + 1 + lid_t - cs]) cylinder(d1 = lid_hole_d, d2 = lid_head_d, h = cs);
            translate([0, 0, lid_lip + 1 + lid_t - 0.01]) cylinder(d = lid_head_d, h = 1);
        }
        // slots over the PSU
        for (x = [pcb_x + 8 : vent_pitch : pcb_x + pcb_l - 8])
            at_in(x - vent_w/2, in_w/2 - vent_l/2, -1) cube([vent_w, vent_l, lid_t + 2]);
    }
}

// Lid flipped for printing, top face on the bed
module lid() {
    translate([0, out_w, out_h + lid_t]) rotate([180, 0, 0]) lid_assembled();
}

// Stand-ins for the viewer
module psu() {
    at_in(pcb_x, pcb_y, floor_t + standoff_h) {
        cube([pcb_l, pcb_w, 1.6]);
        translate([10, 8, 1.6]) cube([pcb_l - 20, pcb_w - 16, psu_h - standoff_h - 1.6]);
    }
    translate([wall + dc_cx, out_w - wall - 15, cable_cz()]) rotate([-90, 0, 0]) cylinder(d = dc_d, h = 30);
}

module iec() {
    translate([0, iec_cy, iec_cz]) {
        // diamond flange, points at the screws
        c = iec_cut[1]/2 + 2;
        rotate([0, -90, 0]) linear_extrude(2)
            polygon([[iec_flange[1]/2, 0], [c, iec_flange[0]/2], [-c, iec_flange[0]/2],
                     [-iec_flange[1]/2, 0], [-c, -iec_flange[0]/2], [c, -iec_flange[0]/2]]);
        translate([0, -iec_cut[0]/2 + 0.3, -iec_cut[1]/2 + 0.3]) cube([iec_depth, iec_cut[0] - 0.6, iec_cut[1] - 0.6]);
    }
}

if (part == "base") base();
else if (part == "lid") lid();
else if (part == "lid_assembled") lid_assembled();
else if (part == "psu") psu();
else if (part == "iec") iec();
else { base(); psu(); iec(); %lid_assembled(); }

echo(BOX = [out_l, out_w, out_h + lid_t]);
