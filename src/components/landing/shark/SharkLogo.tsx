/** Shark signature B (compact), from the brand kit's PNG. One transparent master coloured by currentColor,
 *  so it is white on dark and black on light. Interim: the kit has no vector original yet. */
const SharkLogo = ({ className = "" }: { className?: string }) => (
  <span
    role="img"
    aria-label="Shark"
    className={`inline-block bg-current ${className}`}
    style={{
      aspectRatio: "900 / 187",
      WebkitMask: "url(/shark/shark-wordmark.png) no-repeat center / contain",
      mask: "url(/shark/shark-wordmark.png) no-repeat center / contain",
    }}
  />
);

export default SharkLogo;
