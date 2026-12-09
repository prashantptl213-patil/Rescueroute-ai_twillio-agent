import type { Metadata, Viewport } from "next";
import { Geist, Geist_Mono } from "next/font/google";

import "./globals.css";

const geistSans = Geist({ subsets: ["latin"], variable: "--font-geist-sans" });
const geistMono = Geist_Mono({ subsets: ["latin"], variable: "--font-geist-mono" });

export const metadata: Metadata = {
  title: {
    default: "RescueRoute AI — real-time voice agent for roadside assistance",
    template: "%s · RescueRoute AI",
  },
  description:
    "A real-time AI voice agent that answers roadside-assistance calls: checks safety, understands the problem, " +
    "finds the location, matches a provider, quotes and books — by phone or in the browser.",
  keywords: ["voice AI", "Gemini Live", "Twilio", "FastAPI", "Next.js", "real-time", "agent", "roadside assistance"],
};

export const viewport: Viewport = {
  themeColor: "#05070d",
  colorScheme: "dark",
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html lang="en" className={`${geistSans.variable} ${geistMono.variable} h-full antialiased`}>
      <body className="flex min-h-full flex-col">{children}</body>
    </html>
  );
}
