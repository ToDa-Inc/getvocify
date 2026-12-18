import { VocifySpinner } from "@/components/ui/vocify-loader";
import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { useAuth } from "@/features/auth";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { toast } from "sonner";
import { errorDetail } from "@/shared/lib";
import { ArrowRight } from "lucide-react";
import AuthShell from "./AuthShell";
import { CRM_EMAIL_MATCH_HINT } from "@/lib/identity-hints";
import { THEME_TOKENS } from "@/lib/theme/tokens";

const SignupPage = () => {
  const [fullName, setFullName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [companyName, setCompanyName] = useState("");
  const [isLoading, setIsLoading] = useState(false);
  const { signup } = useAuth();
  const navigate = useNavigate();

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setIsLoading(true);

    try {
      await signup({ fullName, email, password, companyName });
      toast.success("Account created successfully!");
      navigate("/dashboard");
    } catch (error: unknown) {
      toast.error(errorDetail(error, "Signup failed. Please try again."));
    } finally {
      setIsLoading(false);
    }
  };

  return (
    <AuthShell>
      <div className={`w-full max-w-md ${THEME_TOKENS.motion.fadeIn}`}>
        <div className="text-center mb-10">
          <h1 className={`${THEME_TOKENS.typography.pageTitle} mb-2`}>Join Shark</h1>
          <p className={THEME_TOKENS.typography.body}>Start transcribing your voice to CRM</p>
        </div>

        <div className={`${THEME_TOKENS.cards.premium} ${THEME_TOKENS.radius.card} p-10`}>
          <form onSubmit={handleSubmit} className="space-y-4">
            <div className="space-y-2">
              <Label htmlFor="fullName" className={THEME_TOKENS.typography.capsLabel}>Full Name</Label>
              <Input
                id="fullName"
                placeholder="John Doe"
                value={fullName}
                onChange={(e) => setFullName(e.target.value)}
                required
                className="h-12 bg-secondary/5 border-border/40 focus:border-foreground/50"
              />
            </div>
            <div className="space-y-2">
              <Label htmlFor="email" className={THEME_TOKENS.typography.capsLabel}>Email Address</Label>
              <Input
                id="email"
                type="email"
                placeholder="name@company.com"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                required
                className="h-12 bg-secondary/5 border-border/40 focus:border-foreground/50"
              />
              <p className="text-xs text-muted-foreground leading-relaxed">
                {CRM_EMAIL_MATCH_HINT}
              </p>
            </div>
            <div className="space-y-2">
              <Label htmlFor="companyName" className={THEME_TOKENS.typography.capsLabel}>Company (Optional)</Label>
              <Input
                id="companyName"
                placeholder="Acme Inc."
                value={companyName}
                onChange={(e) => setCompanyName(e.target.value)}
                className="h-12 bg-secondary/5 border-border/40 focus:border-foreground/50"
              />
            </div>
            <div className="space-y-2">
              <Label htmlFor="password" className={THEME_TOKENS.typography.capsLabel}>Password</Label>
              <Input
                id="password"
                type="password"
                placeholder="••••••••"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                required
                minLength={8}
                className="h-12 bg-secondary/5 border-border/40 focus:border-foreground/50"
              />
            </div>

            <Button
              type="submit"
              className="w-full h-11 rounded-lg bg-primary text-primary-foreground hover:bg-primary/90 group mt-4"
              disabled={isLoading}
            >
              {isLoading ? (
                <VocifySpinner size={20} tone="onFill" />
              ) : (
                <>
                  <span className="font-bold">Create Account</span>
                  <ArrowRight className="ml-2 h-4 w-4 group-hover:translate-x-1 transition-transform" />
                </>
              )}
            </Button>
          </form>

          <div className="mt-8 text-center">
            <p className="text-sm text-muted-foreground">
              Already have an account?{" "}
              <Link to="/login" className="font-medium text-beige hover:underline">
                Log In
              </Link>
            </p>
          </div>
        </div>
      </div>
    </AuthShell>
  );
};

export default SignupPage;

