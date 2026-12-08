import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "RescueRoute AI",
  description: "Real-time roadside assistance voice agent: dispatch and monitoring dashboard",
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html lang="en" className="h-full antialiased">
      <body className="flex min-h-full flex-col">{children}</body>
    </html>
  );
}
