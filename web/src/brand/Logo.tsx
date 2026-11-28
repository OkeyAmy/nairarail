export function Mark({ className = "h-7 w-7" }: { className?: string }) {
  return (
    <svg
      viewBox="0 0 32 32"
      fill="none"
      aria-hidden="true"
      className={className}
    >
      <rect width="32" height="32" rx="8" fill="var(--accent)" />
      <path
        d="M9.5 22V10h3.1l6.4 8V10h3v12h-3.1l-6.4-8v8h-3Z"
        fill="var(--brand)"
      />
      <path
        d="M7 14.5h18M7 17.5h18"
        stroke="var(--brand)"
        strokeWidth="1.6"
        strokeLinecap="round"
      />
    </svg>
  );
}

export function Wordmark({ className = "" }: { className?: string }) {
  return (
    <span className={`inline-flex items-center gap-2.5 ${className}`}>
      <Mark className="h-7 w-7 shrink-0" />
      <span className="font-display text-[1.45rem] leading-none tracking-[-0.02em]">
        NairaRail
      </span>
    </span>
  );
}
