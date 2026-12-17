import type { Metadata } from "next";
import RedirectToSettings from "@/components/app/RedirectToSettings";

export const metadata: Metadata = { title: { absolute: "WhatsApp, chatbot0" }, robots: { index: false } };

export default function Page() {
  return <RedirectToSettings tab="whatsapp" />;
}
