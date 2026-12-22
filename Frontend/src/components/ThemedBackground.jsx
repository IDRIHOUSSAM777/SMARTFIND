/**
 * Fond thématique SmartFind — version « Smart Building IoT ».
 *
 * Composition (cf. référence reçue) :
 *   1. Dégradé navy profond + halos bleu / cyan
 *   2. Skyline urbaine subtile en bas
 *   3. Bâtiment central wireframe avec étages éclairés
 *   4. 7 équipements connectés en couronne autour du bâtiment
 *   5. Liaisons mesh IoT entre bâtiment et chaque équipement
 *   6. Logo SMARTFIND en grand sur la droite
 *
 * `pointer-events: none` partout — décoratif, n'intercepte aucun clic.
 */

// Position des nœuds en % de la « scène » (carrée, à gauche).
const IOT_NODES = [
  { x: 50, y:  2,  icon: 'fa-tv',          status: 'ok'   },  // top
  { x: 88, y: 15,  icon: 'fa-video',       status: 'ok'   },  // top-right
  { x: 96, y: 50,  icon: 'fa-print',       status: 'ok'   },  // right
  { x: 88, y: 85,  icon: 'fa-microchip',   status: 'ok'   },  // bottom-right
  { x: 12, y: 85,  icon: 'fa-qrcode',      status: 'ok'   },  // bottom-left
  { x:  4, y: 50,  icon: 'fa-sliders',     status: 'busy' },  // left
  { x: 12, y: 15,  icon: 'fa-film',        status: 'ok'   },  // top-left
];

const STATUS_COLOR = {
  ok:   '#10b981',
  busy: '#f59e0b',
  down: '#ef4444',
};

const BUILDING_CX = 50;
const BUILDING_CY = 50;

const ThemedBackground = ({ showLogo = true }) => {
  return (
    <div className="themed-bg" aria-hidden="true">
      <svg
        className="themed-bg-skyline"
        viewBox="0 0 1000 100"
        preserveAspectRatio="xMidYMax slice"
        aria-hidden="true"
      >
        <polygon
          points="0,100 0,82 50,80 60,72 80,72 90,60 110,60 130,68 160,68 175,55 195,55 215,65 245,65 260,50 280,50 300,62 330,62 345,75 375,75 395,55 425,55 445,70 480,70 495,58 520,58 540,68 570,68 590,55 615,55 640,72 670,72 685,60 710,60 730,68 760,68 780,52 805,52 825,68 855,68 875,75 905,75 925,62 955,62 970,75 1000,82 1000,100"
          fill="rgba(8, 17, 35, 0.85)"
        />
        <polygon
          points="0,100 0,90 60,87 80,80 110,80 130,75 160,75 180,80 220,80 240,72 280,72 300,80 340,80 360,76 400,76 425,80 460,80 480,74 520,74 545,80 580,80 605,77 640,77 665,82 700,82 720,76 760,76 785,82 820,82 845,78 880,78 905,82 945,82 965,86 1000,90 1000,100"
          fill="rgba(15, 28, 56, 0.75)"
        />
      </svg>

      <div className="iot-scene">
        <svg
          className="iot-scene-svg"
          viewBox="0 0 100 100"
          preserveAspectRatio="xMidYMid meet"
        >
          <defs>
            <radialGradient id="bldg-window-on" cx="50%" cy="50%" r="50%">
              <stop offset="0%" stopColor="#93c5fd" stopOpacity="0.95" />
              <stop offset="100%" stopColor="#3b82f6" stopOpacity="0.55" />
            </radialGradient>
            <linearGradient id="bldg-front" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%"  stopColor="rgba(40, 70, 130, 0.55)" />
              <stop offset="100%" stopColor="rgba(15, 30, 60, 0.65)" />
            </linearGradient>
            <radialGradient id="ring-glow" cx="50%" cy="50%" r="50%">
              <stop offset="0%"   stopColor="rgba(56, 130, 255, 0.18)" />
              <stop offset="60%"  stopColor="rgba(56, 130, 255, 0.05)" />
              <stop offset="100%" stopColor="rgba(56, 130, 255, 0)" />
            </radialGradient>
            <filter id="soft-glow" x="-30%" y="-30%" width="160%" height="160%">
              <feGaussianBlur stdDeviation="0.8" />
              <feMerge>
                <feMergeNode />
                <feMergeNode in="SourceGraphic" />
              </feMerge>
            </filter>
          </defs>

          <circle cx="50" cy="50" r="42" fill="url(#ring-glow)" />

          {IOT_NODES.map((node, i) => (
            <g key={`link-${i}`}>
              <line
                x1={BUILDING_CX} y1={BUILDING_CY}
                x2={node.x}      y2={node.y}
                stroke="rgba(96, 165, 250, 0.45)"
                strokeWidth="0.18"
                strokeDasharray="0.8 0.6"
              />
              <circle
                r="0.5"
                fill="#60a5fa"
                style={{ animationDelay: `${i * 0.4}s` }}
                className="iot-link-pulse"
              >
                <animateMotion
                  dur="3.5s"
                  repeatCount="indefinite"
                  begin={`${i * 0.45}s`}
                  path={`M ${BUILDING_CX} ${BUILDING_CY} L ${node.x} ${node.y}`}
                />
              </circle>
            </g>
          ))}

          <circle
            cx="50" cy="50" r="42"
            fill="none"
            stroke="rgba(96, 165, 250, 0.20)"
            strokeWidth="0.15"
            strokeDasharray="0.4 0.6"
          />

          {/* Bâtiment Wireframe 3D (Taille Optimisée) */}
          <g transform={`translate(${BUILDING_CX}, ${BUILDING_CY})`} filter="url(#soft-glow)">
            <defs>
              <linearGradient id="face-left" x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor="#1e40af" />
                <stop offset="100%" stopColor="#020617" />
              </linearGradient>
              <linearGradient id="face-right" x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor="#3b82f6" />
                <stop offset="100%" stopColor="#020617" />
              </linearGradient>
              <linearGradient id="face-top" x1="0" y1="0" x2="1" y2="1">
                <stop offset="0%" stopColor="#93c5fd" />
                <stop offset="100%" stopColor="#2563eb" />
              </linearGradient>
              <linearGradient id="win-glow" x1="0" y1="0" x2="1" y2="1">
                <stop offset="0%" stopColor="#00f2ff" />
                <stop offset="100%" stopColor="#3b82f6" />
              </linearGradient>
            </defs>

            {/* Structure principale (Largeur 17) */}
            {/* Toit */}
            <path d="M 0 -32 L 17 -22 L 0 -12 L -17 -22 Z" fill="url(#face-top)" stroke="#bfdbfe" strokeWidth="0.3" />
            {/* Face Gauche */}
            <path d="M -17 -22 L 0 -12 L 0 38 L -17 28 Z" fill="url(#face-left)" stroke="rgba(167, 139, 250, 0.4)" strokeWidth="0.2" />
            {/* Face Droite */}
            <path d="M 17 -22 L 0 -12 L 0 38 L 17 28 Z" fill="url(#face-right)" stroke="rgba(167, 139, 250, 0.4)" strokeWidth="0.2" />

            {/* Bandes de Verre */}
            {[...Array(6)].map((_, floor) => {
              const yBase = -14 + floor * 8;
              return (
                <g key={`floor-${floor}`}>
                  {/* Bande lumineuse Gauche */}
                  <path 
                    d={`M -17 ${yBase} L 0 ${yBase + 10} L 0 ${yBase + 14} L -17 ${yBase + 4} Z`}
                    fill="url(#win-glow)"
                    opacity="0.8"
                  />
                  {/* Bande lumineuse Droite */}
                  <path 
                    d={`M 17 ${yBase} L 0 ${yBase + 10} L 0 ${yBase + 14} L 17 ${yBase + 4} Z`}
                    fill="url(#win-glow)"
                    opacity="0.9"
                  />
                  
                  {/* Piliers verticaux */}
                  {[...Array(5)].map((_, col) => {
                    const s = col / 4;
                    const xL = -17 * (1 - s);
                    const yL = yBase + (s * 10);
                    const xR = 17 * s;
                    const yR = yBase + (1 - s) * 10;
                    return (
                      <g key={`pil-${col}`}>
                        <line x1={xL} y1={yL} x2={xL} y2={yL + 4} stroke="#020617" strokeWidth="1" />
                        <line x1={xR} y1={yR} x2={xR} y2={yR + 4} stroke="#020617" strokeWidth="1" />
                      </g>
                    );
                  })}
                </g>
              );
            })}

            {/* Rez-de-chaussée (Lobby) */}
            <g transform="translate(0, 33)">
               <path d="M -17 0 L 0 10 L 17 0 L 0 -10 Z" fill="#00f2ff" opacity="0.2" filter="url(#soft-glow)" />
               <path d="M -17 0 L 0 10 L 0 14 L -17 4 Z" fill="#00f2ff" opacity="0.8" />
               <path d="M 17 0 L 0 10 L 0 14 L 17 4 Z" fill="#00f2ff" opacity="0.9" />
            </g>

            {/* Arête centrale */}
            <line x1="0" y1="-12" x2="0" y2="47" stroke="#bfdbfe" strokeWidth="0.8" opacity="0.8" />
            
            {/* Antenne principale */}
            <line x1="0" y1="-32" x2="0" y2="-46" stroke="#bfdbfe" strokeWidth="0.4" />
            <circle cx="0" cy="-46" r="1.6" fill="#00f2ff" className="iot-link-pulse" />
          </g>
        </svg>

        {IOT_NODES.map((node, i) => (
          <div
            key={`node-${i}`}
            className="iot-node"
            style={{
              left: `${node.x}%`,
              top: `${node.y}%`,
              animationDelay: `${i * 0.25}s`,
              '--node-status': STATUS_COLOR[node.status],
            }}
          >
            <span className="iot-node-ring" />
            <span className="iot-node-icon">
              <i className={`fa-solid ${node.icon}`} />
            </span>
            <span className="iot-node-status" />
          </div>
        ))}
      </div>

      {/* Logo SMARTFIND positionné sur la droite — affiché seulement si demandé */}
      {showLogo && (
        <div className="themed-bg-logo">
          <div className="themed-bg-logo-text">
            <span className="logo-strong">SMART</span>
            <span className="logo-soft">FIND</span>
          </div>
          <div className="themed-bg-tagline">
            <i className="fa-solid fa-location-crosshairs" />
            <span>Smart Building Wayfinder</span>
          </div>
        </div>
      )}
    </div>
  );
};

export default ThemedBackground;
