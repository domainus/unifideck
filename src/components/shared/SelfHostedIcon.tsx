/**
 * SelfHostedIcon — vector badge for the Self-Hosted Store.
 */
import { FC } from "react";

interface Props {
  size?: number | string;
  color?: string;
}

export const SelfHostedIcon: FC<Props> = ({
  size = 16,
  color = "currentColor",
}) => (
  <svg
    width={size}
    height={size}
    viewBox="0 0 24 24"
    fill="none"
    xmlns="http://www.w3.org/2000/svg"
    aria-hidden="true"
  >
    <rect
      x="3"
      y="4"
      width="18"
      height="6"
      rx="1.8"
      stroke={color}
      strokeWidth="2"
    />
    <rect
      x="3"
      y="14"
      width="18"
      height="6"
      rx="1.8"
      stroke={color}
      strokeWidth="2"
    />
    <circle cx="7.5" cy="7" r="1.2" fill={color} />
    <circle cx="7.5" cy="17" r="1.2" fill={color} />
    <line
      x1="12"
      y1="7"
      x2="17"
      y2="7"
      stroke={color}
      strokeWidth="1.8"
      strokeLinecap="round"
    />
    <line
      x1="12"
      y1="17"
      x2="17"
      y2="17"
      stroke={color}
      strokeWidth="1.8"
      strokeLinecap="round"
    />
  </svg>
);
