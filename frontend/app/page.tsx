import { Hero } from "@/components/landing/hero";
import { Results } from "@/components/landing/results";
import { Architecture, TryItSection, Engineering, HowItWorks, TechStack } from "@/components/landing/sections";
import { SiteFooter, SiteHeader } from "@/components/landing/site-header";

export default function HomePage() {
  return (
    <>
      <SiteHeader />
      <main className="flex-1">
        <Hero />
        <TryItSection />
        <HowItWorks />
        <Engineering />
        <Architecture />
        <Results />
        <TechStack />
      </main>
      <SiteFooter />
    </>
  );
}
