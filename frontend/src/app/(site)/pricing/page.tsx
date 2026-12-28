import { ChatButton, WhatsAppButton } from "@/components/site/ChatCtas";
import { CONTACT_EMAIL, mailto } from "@/content/site";
import { pageMetadata } from "@/lib/seo";

// Pricing is on request. The route stays for old links; it is out of the nav and the sitemap and not indexed.
export const metadata = {
  ...pageMetadata({
    path: "/pricing",
    title: "Pricing on request, chatbot0",
    description:
      "chatbot0 is tailored to your channels and volume, so pricing is on request. Chat with us here or on WhatsApp.",
  }),
  robots: { index: false, follow: true },
};

export default function Page() {
  return (
    <section className="pub-hero pub-hero--short">
      <div className="pub-wrap">
        <div className="pub-section__head">
          <p className="pub-label">Pricing</p>
          <h1 className="pub-title">
            Pricing on <span className="pub-accent">request.</span>
          </h1>
          <p className="pub-lead">
            We build custom agents and do AI consulting, so pricing is tailored to your channels and volume. Tell us what you
            need and we will come back with a clear number.
          </p>
          <div className="pub-actions">
            <ChatButton />
            <WhatsAppButton />
          </div>
          <p className="pub-caption">
            Or email <a className="pub-link" href={mailto("chatbot0 pricing")}>{CONTACT_EMAIL}</a>.
          </p>
        </div>
      </div>
    </section>
  );
}
