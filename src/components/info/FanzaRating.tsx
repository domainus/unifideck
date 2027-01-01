import type { GameMetadata } from "../../types/api";

export function FanzaRating({
  rating,
}: {
  rating: GameMetadata["fanza_rating"];
}) {
  if (!rating) return null;
  return (
    <span>
      ★ {rating.stars.toLocaleString()} / 5 ({rating.count.toLocaleString()})
    </span>
  );
}
