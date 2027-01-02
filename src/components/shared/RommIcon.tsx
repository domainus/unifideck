/**
 * RommIcon — vector cartridge badge for RomM.
 */
import { FC } from "react";

interface Props {
  size?: number | string;
  color?: string;
}

export const RommIcon: FC<Props> = ({ size = 16, color = "currentColor" }) => (
  <svg
    width={size}
    height={size}
    viewBox="0 0 24 24"
    fill="none"
    xmlns="http://www.w3.org/2000/svg"
    aria-hidden="true"
  >
    <path
      d="M5 4h11l3 3v13a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1V4Z"
      stroke={color}
      strokeWidth="2"
      strokeLinejoin="round"
    />
    <rect
      x="8"
      y="7"
      width="8"
      height="6"
      rx="1"
      stroke={color}
      strokeWidth="1.8"
    />
    <line
      x1="9"
      y1="17"
      x2="15"
      y2="17"
      stroke={color}
      strokeWidth="2"
      strokeLinecap="round"
    />
  </svg>
);
