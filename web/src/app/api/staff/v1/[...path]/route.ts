import { relay } from "@/lib/bff";

type Context = { params: Promise<{ path: string[] }> };
const handle = async (request: Request, { params }: Context) => relay("staff", request, (await params).path);
export { handle as DELETE, handle as GET, handle as PATCH, handle as POST };
