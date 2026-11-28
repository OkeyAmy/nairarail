import { useEffect, useRef } from "react";
import { useReducedMotion } from "framer-motion";
import gsap from "gsap";

/**
 * Animates NairaRail's core mechanic (adapted from Earmark's FlowDiagram):
 * USDC leaves Payer/Vault -> Desk swaps atomically -> cNGN + Receipt Memo land together,
 * while an over-cap or unapproved outflow bounces off the Mandate Guard.
 */
export function FlowDiagram({ className = "", large = false }: { className?: string; large?: boolean }) {
  const fs = (n: number) => (large ? Math.round(n * 1.28) : n);
  const root = useRef<SVGSVGElement>(null);
  const still = useReducedMotion();

  useEffect(() => {
    const el = root.current;
    if (!el || still) return;
    const ctx = gsap.context(() => {
      const paths = gsap.utils.toArray<SVGPathElement>(".flow-path");
      paths.forEach((p) => {
        const len = p.getTotalLength();
        gsap.set(p, { strokeDasharray: len, strokeDashoffset: len });
      });
      gsap.set(".node-left", { opacity: 0, y: 6 });
      gsap.set([".coin", ".seal"], { scale: 0, transformOrigin: "center" });
      gsap.set(".blocked", { opacity: 0 });

      const tl = gsap.timeline({ repeat: -1, repeatDelay: 1.6, defaults: { ease: "power2.out" } });
      tl.to(".node-left", { opacity: 1, y: 0, stagger: 0.12, duration: 0.4 })
        .to(paths, { strokeDashoffset: 0, stagger: 0.16, duration: 0.7 }, "-=0.1")
        .to(".coin", { scale: 1, stagger: 0.16, duration: 0.35 }, "<0.15")
        .to(".dest", { scale: 1.03, transformOrigin: "center", duration: 0.25, yoyo: true, repeat: 1 })
        .to(".seal", { scale: 1, duration: 0.4, ease: "back.out(2)" }, "<")
        .to(".blocked", { opacity: 1, duration: 0.3 }, "+=0.25")
        .to(".blocked-arrow", { y: 12, duration: 0.32, ease: "power1.in" })
        .to(".blocked-arrow", { y: 0, duration: 0.6, ease: "elastic.out(1, 0.4)" })
        .to(".blocked", { opacity: 0, duration: 0.4 }, "+=0.65")
        .to([".coin", ".seal"], { scale: 0, duration: 0.3 }, "<")
        .to(paths, { strokeDashoffset: (_i, t: SVGPathElement) => t.getTotalLength(), duration: 0.4 }, "<")
        .to(".node-left", { opacity: 0.35, duration: 0.3 }, "<");
    }, el);
    return () => ctx.revert();
  }, [still]);

  return (
    <svg
      ref={root}
      viewBox="0 0 480 260"
      className={className}
      fill="none"
      role="img"
      aria-label="Atomic USDC to cNGN payout with receipt memo and on-chain mandate cap enforcement"
    >
      <line x1="0" y1="108" x2="480" y2="108" stroke="var(--line)" strokeDasharray="4 8" opacity="0.5" />

      {/* Left: Payer USDC */}
      <g className="node-left">
        <rect x="16" y="76" width="96" height="64" rx="12" fill="var(--bg-raised)" stroke="var(--line)" strokeWidth="1.5" />
        <text x="64" y="103" textAnchor="middle" fontSize={fs(12)} fill="var(--text)" fontFamily="var(--font-sans)" fontWeight="600">
          USDC
        </text>
        <text x="64" y="121" textAnchor="middle" fontSize={fs(10)} fill="var(--text-muted)" fontFamily="var(--font-sans)">
          Payer / Vault
        </text>
      </g>

      {/* Center: Atomic Desk */}
      <g className="node-left">
        <rect x="176" y="76" width="112" height="64" rx="12" fill="var(--accent-soft)" stroke="var(--accent)" strokeWidth="1.8" />
        <text x="232" y="103" textAnchor="middle" fontSize={fs(12)} fill="var(--text)" fontFamily="var(--font-sans)" fontWeight="600">
          Atomic TX
        </text>
        <text x="232" y="121" textAnchor="middle" fontSize={fs(10)} fill="var(--accent)" fontFamily="var(--font-sans)" fontWeight="600">
          Desk + Guard
        </text>
      </g>

      {/* Flow paths */}
      <path className="flow-path" d="M112 108 L 176 108" stroke="var(--accent)" strokeWidth="2.2" />
      <path className="flow-path" d="M288 108 L 348 108" stroke="var(--accent)" strokeWidth="2.2" />

      <circle className="coin" cx="144" cy="108" r="5" fill="var(--accent)" />
      <circle className="coin" cx="318" cy="108" r="5" fill="var(--accent)" />

      {/* Right: Recipient cNGN + Memo */}
      <g className="dest">
        <rect x="348" y="76" width="116" height="64" rx="12" fill="var(--bg-raised)" stroke="var(--accent)" strokeWidth="2" />
        <text x="406" y="103" textAnchor="middle" fontSize={fs(12)} fill="var(--text)" fontFamily="var(--font-sans)" fontWeight="600">
          cNGN
        </text>
        <text x="406" y="121" textAnchor="middle" fontSize={fs(10)} fill="var(--text-muted)" fontFamily="var(--font-sans)">
          Recipient + Memo
        </text>
      </g>

      <g className="seal">
        <circle cx="462" cy="76" r="11" fill="var(--accent)" />
        <path
          d="M457 76.5 l3.4 3.4 L468 72"
          stroke="var(--accent-ink)"
          strokeWidth="2.2"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
      </g>

      {/* Bottom: Over-cap / unapproved blocked */}
      <g className="blocked">
        <g className="blocked-arrow">
          <path d="M232 146 v 26" stroke="var(--danger)" strokeWidth="2" strokeLinecap="round" strokeDasharray="3 5" />
        </g>
        <circle cx="232" cy="194" r="14" fill="none" stroke="var(--danger)" strokeWidth="2" />
        <path d="M226 188 l12 12 M238 188 l-12 12" stroke="var(--danger)" strokeWidth="2" strokeLinecap="round" />
        <text x="232" y="232" textAnchor="middle" fontSize={fs(11)} fill="var(--text-muted)" fontFamily="var(--font-sans)">
          over-cap or unlisted wallet blocked on-chain
        </text>
      </g>
    </svg>
  );
}
