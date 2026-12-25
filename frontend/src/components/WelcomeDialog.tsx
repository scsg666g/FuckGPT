import * as Dialog from "@radix-ui/react-dialog";
import { X } from "lucide-react";
import { useI18n } from "@/lib/i18n-context";
import qrImage from "../../../assets/screenshots/qrcode_1784961442718.jpg";

const QQ_GROUP_URL = "https://qm.qq.com/q/zLpB9sJ9DM";

export default function WelcomeDialog({ children }: { children: React.ReactElement }) {
  const { t } = useI18n();

  return (
    <Dialog.Root>
      <Dialog.Trigger asChild>{children}</Dialog.Trigger>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-[100] bg-slate-950/50" />
        <Dialog.Content className="fixed top-1/2 left-1/2 z-[100] max-h-[92dvh] w-[92vw] max-w-sm -translate-x-1/2 -translate-y-1/2 overflow-auto rounded-2xl border border-[var(--border)] bg-[var(--bg-card)] p-6 shadow-xl">
          <Dialog.Close
            className="absolute right-3 top-3 rounded-md p-1.5 text-[var(--text-muted)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
            title={t("welcome.close")}
          >
            <X className="h-4 w-4" />
          </Dialog.Close>

          <Dialog.Title className="text-center text-lg font-semibold text-[var(--text-primary)]">
            {t("welcome.title")}
          </Dialog.Title>
          <Dialog.Description className="mt-2 text-center text-sm text-[var(--text-muted)]">
            {t("welcome.desc")}
          </Dialog.Description>

          <div className="mt-4 flex justify-center">
            <img
              src={qrImage}
              alt={t("welcome.join")}
              className="h-56 w-56 rounded-lg border border-[var(--border)] object-cover"
            />
          </div>

          <a
            href={QQ_GROUP_URL}
            target="_blank"
            rel="noopener noreferrer"
            className="mt-4 block w-full rounded-lg bg-[var(--accent)] px-4 py-2.5 text-center text-sm font-medium text-white transition-colors hover:bg-[var(--accent-hover)]"
          >
            {t("welcome.join")}
          </a>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
