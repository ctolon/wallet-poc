import { Chat } from "@/components/chat";
import { userSession } from "@/lib/session";

export default async function NewChat() {
  return <Chat name={(await userSession()).name?.split(" ")[0]} />;
}
