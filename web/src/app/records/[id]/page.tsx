import { RecordDetailPage } from "@/components/RecordDetailPage";

type Props = { params: Promise<{ id: string }> };

export async function generateMetadata({ params }: Props) {
  const { id } = await params;
  return { title: `Approval record ${id}` };
}

export default async function RecordRoute({ params }: Props) {
  const { id } = await params;
  return <RecordDetailPage recordId={id} />;
}
