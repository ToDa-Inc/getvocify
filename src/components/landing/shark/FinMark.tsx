/** The Shark fin alone, from the brand kit's transparent master, coloured by currentColor. */
const FinMark = ({ className = "" }: { className?: string }) => (
  <span
    aria-hidden
    className={`inline-block bg-current ${className}`}
    style={{
      aspectRatio: "256 / 180",
      WebkitMask: "url(/shark/shark-fin.png) no-repeat center / contain",
      mask: "url(/shark/shark-fin.png) no-repeat center / contain",
    }}
  />
);

export default FinMark;
