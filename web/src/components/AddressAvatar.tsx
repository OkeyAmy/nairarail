import type { ReactNode } from "react";

/** Deterministic 5x5 identicon drawn from any Solana base58 wallet address. */
export function AddressAvatar({ address, size = 40 }: { address: string; size?: number }) {
  let seed = 0;
  for (let i = 0; i < address.length; i += 1) {
    seed = (seed * 31 + address.charCodeAt(i)) >>> 0;
  }
  const byte = (i: number) => {
    const ch = address.charCodeAt(i % Math.max(1, address.length)) || 42;
    return (ch * 17 + seed + i * 29) & 0xff;
  };
  const hue = Math.round((byte(0) / 255) * 360);
  const cells: ReactNode[] = [];
  for (let y = 0; y < 5; y += 1) {
    for (let x = 0; x < 3; x += 1) {
      if (byte(1 + y * 3 + x) % 2) continue;
      cells.push(<rect key={`${x}-${y}`} x={x} y={y} width="1" height="1" />);
      if (x < 2) cells.push(<rect key={`m${x}-${y}`} x={4 - x} y={y} width="1" height="1" />);
    }
  }

  return (
    <svg
      viewBox="-0.6 -0.6 6.2 6.2"
      width={size}
      height={size}
      aria-hidden="true"
      className="shrink-0 rounded-xl"
      style={{ background: `hsl(${(hue + 25) % 360} 65% 92%)` }}
    >
      <g fill={`hsl(${hue} 58% 36%)`} shapeRendering="crispEdges">
        {cells}
      </g>
    </svg>
  );
}
