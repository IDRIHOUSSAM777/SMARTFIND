import { useEffect, useMemo, useState } from 'react';
import api from '../services/api';

// ============================================================
//  Plan 2D — composant réutilisable
//
//  Source UNIQUE de vérité pour la distribution des salles par
//  étage. Importé par /carte (mode 'view') et par les écrans
//  admin Ajouter/Modifier (mode 'place'). Toute évolution du
//  bâtiment se fait ici → tous les écrans suivent.
//
//  Le mapping est par id_salle pour rester stable même après un
//  renommage de salle ou un changement d'ordre côté API.
// ============================================================

export const FLOOR_LAYOUTS = {
    0: {
        corridor: { x: 5, y: 34, w: 104, h: 14 },
        slots: {
            31: { x: 5,  y: 5,  w: 30, h: 29, doorWall: 'bottom', doorPos: 0.5 }, // Accueil
            32: { x: 35, y: 5,  w: 22, h: 29, doorWall: 'bottom', doorPos: 0.5 }, // Service Clientèle
            33: { x: 57, y: 5,  w: 20, h: 29, doorWall: 'bottom', doorPos: 0.5 }, // Bureau Sécurité
            34: { x: 77, y: 5,  w: 32, h: 29, doorWall: 'bottom', doorPos: 0.5 }, // Vestiaire
            37: { x: 5,  y: 48, w: 22, h: 29, doorWall: 'top',    doorPos: 0.5 }, // Salle d'Attente
            38: { x: 27, y: 48, w: 24, h: 29, doorWall: 'top',    doorPos: 0.5 }, // Salle de Conférence
            35: { x: 51, y: 48, w: 20, h: 29, doorWall: 'top',    doorPos: 0.5 }, // Salle Polyvalente
            36: { x: 71, y: 48, w: 18, h: 29, doorWall: 'top',    doorPos: 0.5 }, // Cafétéria
            40: { x: 89, y: 48, w: 20, h: 29, doorWall: 'top',    doorPos: 0.5 }, // Salle de Pause
        },
    },
    1: {
        corridor: { x: 5, y: 34, w: 104, h: 14 },
        slots: {
            2:  { x: 5,  y: 5,  w: 23, h: 29, doorWall: 'bottom', doorPos: 0.5 }, // Accueil / Lobby
            9:  { x: 28, y: 5,  w: 18, h: 29, doorWall: 'bottom', doorPos: 0.5 }, // Auditorium
            11: { x: 46, y: 5,  w: 16, h: 29, doorWall: 'bottom', doorPos: 0.5 }, // Direction Générale
            4:  { x: 62, y: 5,  w: 15, h: 29, doorWall: 'bottom', doorPos: 0.5 }, // Cafétéria
            3:  { x: 77, y: 5,  w: 32, h: 29, doorWall: 'bottom', doorPos: 0.5 }, // Open Space
            30: { x: 5,  y: 48, w: 20, h: 29, doorWall: 'top',    doorPos: 0.5 }, // Salle Informatique
            29: { x: 25, y: 48, w: 20, h: 29, doorWall: 'top',    doorPos: 0.5 }, // Salle de Formation
            10: { x: 45, y: 48, w: 34, h: 29, doorWall: 'top',    doorPos: 0.5 }, // Salle de Réunion
            8:  { x: 79, y: 48, w: 30, h: 29, doorWall: 'top',    doorPos: 0.5 }, // Salle Serveur
        },
    },
    2: {
        corridor: { x: 5, y: 34, w: 104, h: 14 },
        slots: {
            5:  { x: 5,  y: 5,  w: 36, h: 29, doorWall: 'bottom', doorPos: 0.5 }, // Laboratoire R&D 1
            6:  { x: 41, y: 5,  w: 36, h: 29, doorWall: 'bottom', doorPos: 0.5 }, // Laboratoire R&D 2
            16: { x: 77, y: 5,  w: 32, h: 29, doorWall: 'bottom', doorPos: 0.5 }, // Salle Technique
            12: { x: 5,  y: 48, w: 18, h: 29, doorWall: 'top',    doorPos: 0.5 }, // Bureau 401
            13: { x: 23, y: 48, w: 18, h: 29, doorWall: 'top',    doorPos: 0.5 }, // Bureau 402
            17: { x: 41, y: 48, w: 15, h: 29, doorWall: 'top',    doorPos: 0.5 }, // Bureau 403
            14: { x: 56, y: 48, w: 18, h: 29, doorWall: 'top',    doorPos: 0.5 }, // Salle d'Archives
            15: { x: 74, y: 48, w: 17, h: 29, doorWall: 'top',    doorPos: 0.5 }, // Salle de Reprographie
            18: { x: 91, y: 48, w: 18, h: 29, doorWall: 'top',    doorPos: 0.5 }, // Salle de Stockage
        },
    },
};

const isCorridorRoom = (room) => {
    const n = (room.nom_salle || '').toLowerCase();
    return n.includes('couloir') || n.includes('hall') || n.includes('corridor');
};

const getStatusColor = (status) => {
    const s = String(status).toLowerCase();
    if (s.includes('panne') || s.includes('error') || s.includes('signalé')) return '#e74c3c';
    if (s.includes('occup') || s.includes('reserv')) return '#f39c12';
    return '#27ae60';
};

// ----------------------------------------------------------
//  RoomLabel — affiche le nom d'une salle dans son cadre SVG
//  en évitant les chevauchements avec les pièces voisines.
//
//  Stratégie :
//   1. Si le nom tient sur une ligne au fontSize par défaut → 1 ligne.
//   2. Sinon, on coupe sur l'espace donnant les 2 lignes les plus
//      équilibrées (ex. « Direction Générale » → « Direction » /
//      « Générale »).
//   3. Si même la coupe la plus équilibrée déborde, on rétrécit la
//      police proportionnellement (plancher : 1.4 unités SVG).
//   4. Si le nom est un seul mot trop long, on rétrécit aussi.
//
//  Largeur de caractère estimée à ~1.05 unité SVG pour fontSize 2.2
//  (police Inter 600).
// ----------------------------------------------------------
export function RoomLabel({ room, fill = '#334155', baseFontSize = 2.2, fontWeight = 600 }) {
    const { x, y, w, h } = room;
    const name = room.nom_salle || '';
    // Largeur moyenne d'un caractère pour Inter 600 + letterSpacing 0.3
    // (lettres capitales, diacritiques FR é/è/ê/à/ô incluses). Estimation
    // calibrée empiriquement — préférer trop large que trop juste.
    const charW = baseFontSize * 0.62;
    const padding = 2.0;
    const usable = Math.max(0, w - padding * 2);

    const cx = x + w / 2;
    const cy = y + h / 2;

    // 1) Tient sur une ligne ?
    if (name.length * charW <= usable) {
        return (
            <text x={cx} y={cy + 0.5}
                textAnchor="middle" dominantBaseline="middle"
                fill={fill} fontSize={baseFontSize}
                fontFamily="'Inter', 'Roboto', sans-serif" fontWeight={fontWeight}
                letterSpacing="0.3"
                style={{ pointerEvents: 'none', userSelect: 'none' }}>
                {name}
            </text>
        );
    }

    // 2) On cherche la coupe la plus équilibrée
    const words = name.split(/\s+/).filter(Boolean);
    let line1 = name, line2 = '';
    if (words.length >= 2) {
        let bestSplit = 1;
        let bestDiff = Infinity;
        for (let i = 1; i < words.length; i++) {
            const left = words.slice(0, i).join(' ');
            const right = words.slice(i).join(' ');
            const diff = Math.abs(left.length - right.length);
            if (diff < bestDiff) {
                bestSplit = i;
                bestDiff = diff;
            }
        }
        line1 = words.slice(0, bestSplit).join(' ');
        line2 = words.slice(bestSplit).join(' ');
    }

    // 3) Calcul du fontSize qui fait tenir la plus longue des 2 lignes
    const longest = Math.max(line1.length, line2.length || 0);
    const fittedFontSize = longest * charW > usable
        ? Math.max(1.4, baseFontSize * (usable / (longest * charW)))
        : baseFontSize;

    // Mot unique trop long → 1 ligne, plus petite
    if (!line2) {
        return (
            <text x={cx} y={cy + 0.5}
                textAnchor="middle" dominantBaseline="middle"
                fill={fill} fontSize={fittedFontSize}
                fontFamily="'Inter', 'Roboto', sans-serif" fontWeight={fontWeight}
                style={{ pointerEvents: 'none', userSelect: 'none' }}>
                {name}
            </text>
        );
    }

    // Deux lignes centrées verticalement
    const lineGap = fittedFontSize * 1.05;
    return (
        <g style={{ pointerEvents: 'none', userSelect: 'none' }}>
            <text x={cx} y={cy - lineGap / 2 + 0.4}
                textAnchor="middle" dominantBaseline="middle"
                fill={fill} fontSize={fittedFontSize}
                fontFamily="'Inter', 'Roboto', sans-serif" fontWeight={fontWeight}>
                {line1}
            </text>
            <text x={cx} y={cy + lineGap / 2 + 0.4}
                textAnchor="middle" dominantBaseline="middle"
                fill={fill} fontSize={fittedFontSize}
                fontFamily="'Inter', 'Roboto', sans-serif" fontWeight={fontWeight}>
                {line2}
            </text>
        </g>
    );
}


// Door arc — extrait de Carte.jsx pour rester graphiquement identique.
function DoorArc({ room }) {
    const r = 4;
    const gap = r;
    const { x, y, w, h, doorWall, doorPos } = room;
    if (doorWall === 'bottom') {
        const dx = x + w * doorPos;
        return (
            <g>
                <line x1={dx - gap / 2} y1={y + h} x2={dx + gap / 2} y2={y + h} stroke="#f8f9fb" strokeWidth="1.2" />
                <line x1={dx - gap / 2} y1={y + h} x2={dx - gap / 2} y2={y + h - r} stroke="#4a5568" strokeWidth="0.35" />
                <path d={`M ${dx - gap / 2},${y + h - r} A ${r},${r} 0 0,0 ${dx + gap / 2},${y + h}`} fill="none" stroke="#4a5568" strokeWidth="0.3" strokeDasharray="0.8,0.5" />
            </g>
        );
    }
    if (doorWall === 'top') {
        const dx = x + w * doorPos;
        return (
            <g>
                <line x1={dx - gap / 2} y1={y} x2={dx + gap / 2} y2={y} stroke="#f8f9fb" strokeWidth="1.2" />
                <line x1={dx - gap / 2} y1={y} x2={dx - gap / 2} y2={y + r} stroke="#4a5568" strokeWidth="0.35" />
                <path d={`M ${dx - gap / 2},${y + r} A ${r},${r} 0 0,1 ${dx + gap / 2},${y}`} fill="none" stroke="#4a5568" strokeWidth="0.3" strokeDasharray="0.8,0.5" />
            </g>
        );
    }
    return null;
}

/**
 * Plan 2D d'un étage — composant partagé entre /carte, /admin/add et
 * /admin/equipments/:id/edit.
 *
 * Props :
 *   etage          (number)   étage à afficher
 *   salles         (array?)   liste complète {id_salle,nom_salle,num_etage}.
 *                             Si absent, le composant fetch /search/filters lui-même.
 *   objets         (array?)   pins de statut affichés (mode view)
 *   mode           ('view'|'place')  par défaut 'view'
 *   value          ({id_salle,pos_x,pos_y}|null)  position courante (mode place)
 *   onChange       (fn)       appelé en mode place quand l'admin clique dans une salle
 *   onRoomSelect   (fn?)      mode view — clic salle
 *   onObjetSelect  (fn?)      mode view — clic objet
 *   selectedRoomId, selectedObjetId  pour highlight
 *   height         (string)   ex. '400px'
 */
export default function FloorPlanMap({
    etage,
    salles: sallesProp,
    objets,
    mode = 'view',
    value = null,
    onChange,
    onRoomSelect,
    onObjetSelect,
    selectedRoomId,
    selectedObjetId,
    height = '100%',
}) {
    const [sallesFetched, setSallesFetched] = useState(null);

    useEffect(() => {
        if (sallesProp) return;
        let cancelled = false;
        api.get('/search/filters')
            .then(res => {
                if (!cancelled) setSallesFetched(res.data?.salles || []);
            })
            .catch(() => { if (!cancelled) setSallesFetched([]); });
        return () => { cancelled = true; };
    }, [sallesProp]);

    const salles = sallesProp ?? sallesFetched ?? [];

    const sallesActuelles = useMemo(
        () => salles.filter(s => s.num_etage === etage),
        [salles, etage]
    );

    const { mainRooms, corridorRooms } = useMemo(() => {
        const main = [], corridors = [];
        sallesActuelles.forEach(s => isCorridorRoom(s) ? corridors.push(s) : main.push(s));
        return { mainRooms: main, corridorRooms: corridors };
    }, [sallesActuelles]);

    const layout = FLOOR_LAYOUTS[etage] ?? FLOOR_LAYOUTS[1];
    const corridorArea = layout.corridor;

    const slotsTopRow = useMemo(
        () => Object.values(layout.slots).filter(s => s.y < corridorArea.y).sort((a, b) => a.x - b.x),
        [layout, corridorArea]
    );
    const slotsBotRow = useMemo(
        () => Object.values(layout.slots).filter(s => s.y >= corridorArea.y + corridorArea.h).sort((a, b) => a.x - b.x),
        [layout, corridorArea]
    );

    const topWallXs = useMemo(() => {
        if (!slotsTopRow.length) return [];
        const xs = slotsTopRow.map(s => s.x);
        const last = slotsTopRow[slotsTopRow.length - 1];
        return [...xs, last.x + last.w];
    }, [slotsTopRow]);

    const botWallXs = useMemo(() => {
        if (!slotsBotRow.length) return [];
        const xs = slotsBotRow.map(s => s.x);
        const last = slotsBotRow[slotsBotRow.length - 1];
        return [...xs, last.x + last.w];
    }, [slotsBotRow]);

    const roomsToRender = useMemo(() => {
        return mainRooms
            .map(r => {
                const slot = layout.slots[r.id_salle];
                return slot ? { ...r, ...slot } : null;
            })
            .filter(Boolean);
    }, [mainRooms, layout]);

    const roomSlotMap = useMemo(() => {
        const m = {};
        roomsToRender.forEach(r => { m[r.id_salle] = r; });
        return m;
    }, [roomsToRender]);

    const objectsByRoom = useMemo(() => {
        const m = {};
        (objets || []).forEach(o => {
            if (!m[o.id_salle]) m[o.id_salle] = [];
            m[o.id_salle].push(o);
        });
        return m;
    }, [objets]);

    // En mode 'place' : un clic dans une pièce capture la position relative
    // (0-100 %) à l'intérieur de la pièce et appelle onChange.
    const handleSVGClick = (e) => {
        if (mode !== 'place') return;
        const svg = e.currentTarget;
        const pt = svg.createSVGPoint();
        pt.x = e.clientX;
        pt.y = e.clientY;
        const p = pt.matrixTransform(svg.getScreenCTM().inverse());
        const room = roomsToRender.find(r =>
            p.x >= r.x && p.x <= r.x + r.w &&
            p.y >= r.y && p.y <= r.y + r.h
        );
        if (!room || !onChange) return;
        const relX = ((p.x - room.x) / room.w) * 100;
        const relY = ((p.y - room.y) / room.h) * 100;
        onChange({
            id_salle: room.id_salle,
            nom_salle: room.nom_salle,
            pos_x: Math.round(relX * 10) / 10,
            pos_y: Math.round(relY * 10) / 10,
        });
    };

    const placedSlot = (mode === 'place' && value && value.id_salle != null)
        ? roomSlotMap[value.id_salle]
        : null;

    const selectedRoomKey = String(selectedRoomId ?? (mode === 'place' ? value?.id_salle ?? '' : ''));

    return (
        <svg
            className={`cad-floor-svg fpm-map fpm-mode-${mode}`}
            width="100%"
            height={height}
            viewBox="0 0 140 90"
            preserveAspectRatio="xMidYMid meet"
            onClick={handleSVGClick}
            style={{ cursor: mode === 'place' ? 'crosshair' : 'default', display: 'block' }}
        >
            <defs>
                <pattern id="fpm-dot-grid" width="3" height="3" patternUnits="userSpaceOnUse">
                    <circle cx="1.5" cy="1.5" r="0.15" fill="#b0bac9" opacity="0.5" />
                </pattern>
                <filter id="fpm-pin-shadow" x="-40%" y="-20%" width="180%" height="160%">
                    <feDropShadow dx="0.3" dy="0.6" stdDeviation="0.5" floodColor="rgba(0,0,0,0.35)" />
                </filter>
            </defs>

            <rect width="140" height="90" fill="#f8f9fb" />
            <rect width="140" height="90" fill="url(#fpm-dot-grid)" />

            {/* Coque du bâtiment */}
            <rect x="3" y="3" width="109" height="76" rx="0.8" fill="none" stroke="#334155" strokeWidth="0.8" />
            <rect x="4" y="4" width="107" height="74" rx="0.4" fill="none" stroke="#334155" strokeWidth="0.15" opacity="0.25" />

            {/* Salles */}
            {roomsToRender.map(room => {
                const isHighlighted = selectedRoomKey === String(room.id_salle);
                return (
                    <g key={room.id_salle}
                       style={{ cursor: mode === 'place' ? 'crosshair' : 'pointer' }}
                       onClick={(e) => {
                           if (mode !== 'place' && onRoomSelect) {
                               e.stopPropagation();
                               onRoomSelect(room);
                           }
                       }}>
                        <rect x={room.x} y={room.y} width={room.w} height={room.h}
                            fill={isHighlighted ? "rgba(37,99,235,0.15)" : "rgba(100,130,180,0.025)"}
                            stroke={isHighlighted ? "#2563eb" : "none"}
                            strokeWidth="0.8"
                            style={{ transition: 'all 0.2s ease-in-out' }}
                        />
                        <DoorArc room={room} />
                        <RoomLabel room={room} />

                    </g>
                );
            })}

            {/* Couloir */}
            <rect x={corridorArea.x} y={corridorArea.y} width={corridorArea.w} height={corridorArea.h}
                fill="rgba(100,130,180,0.035)" stroke="#334155" strokeWidth="0.5" />
            <text x={corridorArea.x + corridorArea.w / 2} y={corridorArea.y + corridorArea.h / 2 + 0.5}
                textAnchor="middle" dominantBaseline="middle"
                fill="#64748b" fontSize="1.8" fontFamily="'Inter', sans-serif" fontWeight="500"
                letterSpacing="1"
                style={{ pointerEvents: 'none', userSelect: 'none' }}>
                {corridorRooms[0]?.nom_salle || 'Couloir'}
            </text>

            {/* Murs */}
            {topWallXs.map(x => <line key={`v-top-${x}`} x1={x} y1="5" x2={x} y2="34" stroke="#334155" strokeWidth="0.4" />)}
            {botWallXs.map(x => <line key={`v-bot-${x}`} x1={x} y1="48" x2={x} y2="77" stroke="#334155" strokeWidth="0.4" />)}
            <line x1="5" y1="5" x2="109" y2="5" stroke="#334155" strokeWidth="0.4" />
            <line x1="5" y1="34" x2="109" y2="34" stroke="#334155" strokeWidth="0.4" />
            <line x1="5" y1="48" x2="109" y2="48" stroke="#334155" strokeWidth="0.4" />
            <line x1="5" y1="77" x2="109" y2="77" stroke="#334155" strokeWidth="0.4" />

            {/* Pins existants — mode view uniquement */}
            {mode !== 'place' && (objets || []).map(point => {
                const slot = roomSlotMap[point.id_salle];
                if (!slot) return null;
                const color = getStatusColor(point.statut);
                let fx, fy;
                if (point.pos_x != null && point.pos_y != null) {
                    fx = slot.x + (point.pos_x / 100) * slot.w;
                    fy = slot.y + (point.pos_y / 100) * slot.h;
                } else {
                    const h1 = (point.id_objet * 17) % 100;
                    const h2 = (point.id_objet * 31) % 100;
                    fx = slot.x + slot.w / 2 + (h1 / 100) * slot.w * 0.4 - slot.w * 0.2;
                    fy = slot.y + slot.h / 2 + (h2 / 100) * slot.h * 0.25 - slot.h * 0.125;
                }
                const ph = 5.5, cr = 1.4;
                const headY = fy - ph + cr + 0.5;
                return (
                    <g key={point.id_objet} style={{ cursor: 'pointer' }}
                       onClick={(e) => { e.stopPropagation(); onObjetSelect && onObjetSelect(point); }}>
                        <ellipse cx={fx} cy={fy + 0.3} rx="1" ry="0.35" fill="rgba(0,0,0,0.18)" />
                        <path d={`M ${fx} ${fy}
                            C ${fx + 1.2} ${fy - ph * 0.4} ${fx + cr} ${fy - ph + 0.4} ${fx + cr} ${headY}
                            A ${cr} ${cr} 0 1 0 ${fx - cr} ${headY}
                            C ${fx - cr} ${fy - ph + 0.4} ${fx - 1.2} ${fy - ph * 0.4} ${fx} ${fy} Z`}
                            fill={color} stroke="rgba(255,255,255,0.9)" strokeWidth="0.35"
                            filter="url(#fpm-pin-shadow)" />
                        <circle cx={fx} cy={headY} r="0.7" fill="white" opacity="0.92" />
                        {String(selectedObjetId) === String(point.id_objet) && (
                            <circle cx={fx} cy={headY} r="2.8" fill="none" stroke={color}
                                strokeWidth="0.4" strokeDasharray="1.2,0.7" style={{ pointerEvents: 'none' }} />
                        )}
                    </g>
                );
            })}

            {/* Pin de placement (mode place) */}
            {mode === 'place' && placedSlot && value?.pos_x != null && (() => {
                const fx = placedSlot.x + (value.pos_x / 100) * placedSlot.w;
                const fy = placedSlot.y + (value.pos_y / 100) * placedSlot.h;
                const ph = 6.5, cr = 1.6;
                const headY = fy - ph + cr + 0.5;
                return (
                    <g style={{ pointerEvents: 'none' }}>
                        <ellipse cx={fx} cy={fy + 0.3} rx="1.4" ry="0.45" fill="rgba(0,0,0,0.2)" />
                        <path d={`M ${fx} ${fy}
                            C ${fx + 1.4} ${fy - ph * 0.4} ${fx + cr} ${fy - ph + 0.4} ${fx + cr} ${headY}
                            A ${cr} ${cr} 0 1 0 ${fx - cr} ${headY}
                            C ${fx - cr} ${fy - ph + 0.4} ${fx - 1.4} ${fy - ph * 0.4} ${fx} ${fy} Z`}
                            fill="#ef4444" stroke="white" strokeWidth="0.45"
                            filter="url(#fpm-pin-shadow)" />
                        <circle cx={fx} cy={headY} r="0.85" fill="white" />
                        <circle cx={fx} cy={headY} r="3" fill="none" stroke="#ef4444"
                            strokeWidth="0.35" opacity="0.5" />
                    </g>
                );
            })()}

            {/* Indication mode placement */}
            {mode === 'place' && roomsToRender.length === 0 && (
                <text x="70" y="45" textAnchor="middle" fontSize="3" fill="#94a3b8">
                    Aucune salle configurée pour cet étage.
                </text>
            )}
        </svg>
    );
}
