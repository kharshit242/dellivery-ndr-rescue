import { redirect } from "next/navigation";

export default function SimulatorRedirectPage() {
  redirect("/?tab=chat");
}
