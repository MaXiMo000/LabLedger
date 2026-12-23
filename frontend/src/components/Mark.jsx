/** LabLedger's mark: three rules that become one line. Also the favicon. */
export default function Mark({ size = 20 }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" aria-hidden="true" focusable="false">
      <path
        d="M3 5.5h4.5c3.5 0 4.5 6.5 8 6.5H21M3 12h18M3 18.5h4.5c3.5 0 4.5-6.5 8-6.5"
        fill="none"
        stroke="currentColor"
        strokeWidth="2.25"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}
