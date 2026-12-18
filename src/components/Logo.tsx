import SharkLogo from "@/components/landing/shark/SharkLogo";

interface LogoProps {
  className?: string;
  size?: "sm" | "md" | "lg";
  /** On a dark surface the wordmark turns white. */
  onDark?: boolean;
}

/** The Shark wordmark (formerly Vocify), drawn in the text colour so it follows light and dark themes. */
const Logo = ({ className = "", size = "md", onDark = false }: LogoProps) => {
  const sizeClasses = {
    sm: "h-5",
    md: "h-6",
    lg: "h-8",
  };

  return (
    <div className={`flex items-center ${onDark ? "text-white" : "text-foreground"} ${className}`}>
      <SharkLogo className={sizeClasses[size]} />
    </div>
  );
};

export default Logo;
