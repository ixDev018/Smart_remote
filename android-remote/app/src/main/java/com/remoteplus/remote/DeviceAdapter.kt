package com.remoteplus.remote

import android.content.res.ColorStateList
import android.view.LayoutInflater
import android.view.View
import android.view.ViewGroup
import androidx.core.content.ContextCompat
import androidx.recyclerview.widget.RecyclerView
import com.remoteplus.remote.databinding.ItemDeviceBinding

/**
 * Renders discovered & saved desktop devices in the Wi-Fi Device Hub.
 */
class DeviceAdapter(
    private val onSelect: (RemoteDevice) -> Unit,
    private val onForget: (RemoteDevice) -> Unit
) : RecyclerView.Adapter<DeviceAdapter.DeviceViewHolder>() {

    private val items = mutableListOf<RemoteDevice>()

    fun submitList(devices: List<RemoteDevice>) {
        items.clear()
        items.addAll(devices)
        notifyDataSetChanged()
    }

    override fun onCreateViewHolder(parent: ViewGroup, viewType: Int): DeviceViewHolder {
        val binding = ItemDeviceBinding.inflate(
            LayoutInflater.from(parent.context),
            parent,
            false
        )
        return DeviceViewHolder(binding)
    }

    override fun getItemCount(): Int = items.size

    override fun onBindViewHolder(holder: DeviceViewHolder, position: Int) {
        holder.bind(items[position])
    }

    inner class DeviceViewHolder(
        private val binding: ItemDeviceBinding
    ) : RecyclerView.ViewHolder(binding.root) {

        fun bind(device: RemoteDevice) {
            val ctx = binding.root.context
            binding.tvDeviceName.text = device.name
            binding.tvOsBadge.text = device.displayOs()

            val dotColor = ContextCompat.getColor(
                ctx,
                if (device.isOnline) R.color.status_online else R.color.status_offline
            )
            binding.viewStatusDot.backgroundTintList = ColorStateList.valueOf(dotColor)

            val statusLabel = if (device.isOnline) {
                val ping = device.latencyMs?.let { " · ${it} ms" } ?: ""
                "Online (${device.discoverySource})$ping"
            } else {
                "Offline · Saved device"
            }
            binding.tvDeviceAddress.text = "${device.host}:${device.port} · $statusLabel"

            val metaText = when {
                !device.isOnline -> "Tap to test & connect"
                device.micReady -> "Touchpad · Keyboard · Virtual Mic Ready"
                else -> "Touchpad · Keyboard · Voice Dictation"
            }
            binding.tvDeviceMeta.text = metaText
            binding.tvDeviceMeta.setTextColor(
                ContextCompat.getColor(
                    ctx,
                    if (device.isOnline && device.micReady) R.color.accent_teal else R.color.text_muted
                )
            )

            binding.root.alpha = if (device.isOnline) 1.0f else 0.72f
            binding.root.setOnClickListener { onSelect(device) }

            binding.btnForget.visibility = if (device.isSaved) View.VISIBLE else View.GONE
            binding.btnForget.setOnClickListener { onForget(device) }
        }
    }
}
