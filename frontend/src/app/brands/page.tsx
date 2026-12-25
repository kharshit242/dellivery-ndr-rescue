import { redirect } from "next/navigation";

export default function BrandsRedirectPage() {
  redirect("/?tab=brands");
}
