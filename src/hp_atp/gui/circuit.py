"""Shared, data-driven refrigerant schematic for monitoring and editing."""

from dataclasses import replace
from math import atan2, cos, hypot, sin
from uuid import uuid4

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPainterPath, QPainterPathStroker, QPen, QPolygonF
from PySide6.QtWidgets import (
    QGraphicsItem, QGraphicsLineItem, QGraphicsPathItem, QGraphicsPolygonItem, QGraphicsRectItem,
    QGraphicsScene, QGraphicsSimpleTextItem, QGraphicsView, QScrollArea, QWidget,
)

from hp_atp.core.config_manager import ConfigError
from hp_atp.gui import theme
from hp_atp.storage.circuit_layout import CircuitLayout, CircuitLink, CircuitNode, TAP_SENSORS

PIPE_ATTACHMENTS = {
    "temperature_sensor": "circuit_pick_temperature_surface",
    "pressure_sensor": "circuit_pick_pressure_tap",
}


def symbol_path(kind: str) -> QPainterPath:
    path = QPainterPath()

    def stroke(points, *, closed=False):
        path.moveTo(*points[0])
        for point in points[1:]:
            path.lineTo(*point)
        if closed:
            path.closeSubpath()

    if kind in ("compressor", "circuit_pump"):
        path.addEllipse(-21, -21, 42, 42)
        stroke([(-10, -9), (-10, 9), (11, 0)], closed=True)
    elif kind in ("exchanger", "evaporator"):
        path.addRoundedRect(QRectF(-31, -19, 62, 38), 2, 2)
        stroke([(-31, 0), (-23, 0), (-17, -11), (-8, 11), (0, -11), (8, 11), (17, -11), (23, 0), (31, 0)])
        if kind == "evaporator":
            stroke([(-26, 23), (-17, 28), (-8, 23), (1, 28), (10, 23), (19, 28), (27, 23)])
    elif kind in ("eev", "valve"):
        stroke([(-25, -13), (0, 0), (-25, 13)], closed=True)
        stroke([(25, -13), (0, 0), (25, 13)], closed=True)
        if kind == "eev":
            stroke([(0, 0), (0, -18)])
            path.addRect(-7, -30, 14, 12)
    elif kind in ("accumulator", "circuit_receiver", "circuit_separator"):
        path.addRoundedRect(QRectF(-18, -29, 36, 58), 13, 13)
        stroke([(-16, 8), (16, 8)])
    elif kind == "circuit_filter":
        stroke([(-26, 0), (0, -15), (26, 0), (0, 15)], closed=True)
        stroke([(-7, -10), (-7, 10)])
        stroke([(7, -10), (7, 10)])
    elif kind == "circuit_junction":
        path.addEllipse(-4, -4, 8, 8)
    elif kind == "circuit_surface_anchor":
        path.moveTo(0, 0)
    elif kind == "temperature_sensor":
        path.addRoundedRect(QRectF(-18, -13, 36, 26), 6, 6)
    else:
        path.addEllipse(-17, -17, 34, 34)
    return path


class NodeItem(QGraphicsPathItem):
    def __init__(self, graph, node: CircuitNode) -> None:
        super().__init__()
        self.graph, self.node = graph, node
        self.setZValue(2)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable, graph.editable)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, graph.editable)
        self.title = QGraphicsSimpleTextItem(self)
        self.detail = QGraphicsSimpleTextItem(self)
        self.signal_tag = QGraphicsSimpleTextItem(self)
        self.signal_tag.setBrush(QColor(theme.CURVES[1]))
        self.signal_line = QGraphicsLineItem(12, -12, 34, -34, self)
        self.signal_line.setPen(QPen(QColor(theme.CURVES[1]), 1.5, Qt.PenStyle.DashLine))
        self.drawn_kind = None
        self.title.setBrush(QColor(theme.TEXT))
        self.detail.setBrush(QColor(theme.MUTED))
        self.setPos(node.x, node.y)
        self.refresh("")

    def boundingRect(self) -> QRectF:
        return self.path().controlPointRect().adjusted(-5, -5, 5, 5)

    def shape(self) -> QPainterPath:
        hit_area = QPainterPath()
        hit_area.addRect(self.boundingRect())
        return hit_area

    def update_symbol(self) -> None:
        kind = self.graph.symbol_kind(self.node)
        if kind != self.drawn_kind:
            self.setPath(symbol_path(kind))
            self.box = self.path().boundingRect()
            self.drawn_kind = kind
            self.graph.update_links_for(self.node.id)

    def refresh(self, detail: str, tooltip_detail: str = "") -> None:
        self.update_symbol()
        title = self.graph.node_name(self.node)
        show_title = self.node.kind != "circuit_junction" or bool(self.node.name)
        instrument = self.node.sensor is not None
        self.text(self.title, title if show_title else "", -10 if instrument else self.box.bottom() + 5,
                  left=25 if instrument else None)
        self.text(self.detail, detail, 7 if instrument else self.box.bottom() + 22,
                  left=25 if instrument else None)
        flow = self.node.kind == "flow_meter"
        self.signal_tag.setVisible(flow)
        self.signal_line.setVisible(flow)
        if flow:
            self.text(self.signal_tag, self.graph.sensor_label(self.node), -45, left=38)
        tooltip = f"{title} · {tooltip_detail or detail}" if detail else title
        self.setToolTip(tooltip)

    @staticmethod
    def text(item, value: str, y: float, *, left: float | None = None) -> None:
        visible = QFontMetrics(item.font()).elidedText(value, Qt.TextElideMode.ElideRight, 138)
        if item.text() != visible:
            item.setText(visible)
        item.setPos(-item.boundingRect().width() / 2 if left is None else left, y)

    def itemChange(self, change, value):
        result = super().itemChange(change, value)
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged:
            self.graph.update_links_for(self.node.id)
        return result

    def paint(self, painter, option, widget=None) -> None:
        kind = self.graph.symbol_kind(self.node)
        marker, base = {
            "pressure_sensor": ("P", theme.PRIMARY),
            "temperature_sensor": ("TC", theme.CURVES[3]),
            "flow_meter": ("F", theme.CURVES[1]),
            "sensor": ("S", theme.MUTED),
            "air_temperature": ("AT", theme.CURVES[3]),
            "air_humidity": ("RH", theme.CURVES[1]),
            "air_flow": ("AF", theme.PRIMARY),
            "air_speed": ("AV", theme.SIMULATION),
        }.get(kind, ("", theme.TEXT))
        color = theme.SIMULATION if self.isSelected() else base
        painter.setBrush(QColor(color if kind == "circuit_junction" else theme.SURFACE))
        painter.setPen(QPen(QColor(color), 2.6 if self.isSelected() else 1.8))
        painter.drawPath(self.path())
        if marker:
            painter.drawText(self.box, Qt.AlignmentFlag.AlignCenter, marker)


class LinkItem(QGraphicsPathItem):
    def __init__(self, model, start, end, editable) -> None:
        super().__init__()
        self.model, self.start, self.end = model, start, end
        self.arrow = QGraphicsPolygonItem(self)
        self.contact_pad = QGraphicsRectItem(self)
        self.contact_pad.setPen(QPen(Qt.PenStyle.NoPen))
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, editable)
        self.setZValue(0)
        self.route()

    def boundingRect(self) -> QRectF:
        return self.path().controlPointRect().adjusted(-6, -6, 6, 6)

    def shape(self) -> QPainterPath:
        selection = QPainterPathStroker()
        selection.setWidth(11)
        return selection.createStroke(self.path())

    def route(self) -> None:
        start, end = self.start.pos(), self.end.pos()
        horizontal = abs(end.x() - start.x()) >= abs(end.y() - start.y())
        delta = end.x() - start.x() if horizontal else end.y() - start.y()
        direction = 1 if delta >= 0 else -1
        axis = QPointF(direction, 0) if horizontal else QPointF(0, direction)
        start += axis * (self.start.box.width() if horizontal else self.start.box.height()) / 2
        end -= axis * (self.end.box.width() if horizontal else self.end.box.height()) / 2
        surface = self.attachment_kind() == "temperature_sensor"
        start_contact = surface and self.start.node.kind == "circuit_junction"
        end_contact = surface and self.end.node.kind == "circuit_junction"
        self.contact_pad.setVisible(start_contact or end_contact)
        if start_contact or end_contact:
            center = self.start.pos() + axis * 3 if start_contact else self.end.pos() - axis * 3
            self.contact_pad.setRect(QRectF(-1.5, -5, 3, 10) if horizontal else QRectF(-5, -1.5, 10, 3))
            self.contact_pad.setPos(center)
            if start_contact:
                start = center
            else:
                end = center
        if horizontal:
            middle = (start.x() + end.x()) / 2
            corners = (QPointF(middle, start.y()), QPointF(middle, end.y()))
        else:
            middle = (start.y() + end.y()) / 2
            corners = (QPointF(start.x(), middle), QPointF(end.x(), middle))
        path = QPainterPath(start)
        for point in (*corners, end):
            path.lineTo(point)
        self.setPath(path)
        tip, before = path.pointAtPercent(.75), path.pointAtPercent(.73)
        angle = atan2(tip.y() - before.y(), tip.x() - before.x())
        self.arrow.setPolygon(QPolygonF([
            tip, tip - QPointF(10 * cos(angle - .45), 10 * sin(angle - .45)),
            tip - QPointF(10 * cos(angle + .45), 10 * sin(angle + .45)),
        ]))
        self.arrow.setVisible(self.model.kind != "tap")
        self.update_style()

    def attachment_kind(self) -> str:
        if self.model.kind == "tap":
            sensor = self.start if self.start.node.sensor else self.end
            return sensor.drawn_kind
        return ""

    def nearest_point(self, position) -> tuple[QPointF, bool]:
        path = self.path()
        best, horizontal, distance = path.pointAtPercent(.5), True, float("inf")
        for index in range(1, path.elementCount()):
            a, b = path.elementAt(index - 1), path.elementAt(index)
            dx, dy = b.x - a.x, b.y - a.y
            length = dx * dx + dy * dy
            if not length:
                continue
            along = min(1, max(0, ((position.x() - a.x) * dx + (position.y() - a.y) * dy) / length))
            point = QPointF(a.x + along * dx, a.y + along * dy)
            gap = hypot(position.x() - point.x(), position.y() - point.y())
            if gap < distance:
                best, horizontal, distance = point, abs(dx) > abs(dy), gap
        return best, horizontal

    def update_style(self) -> None:
        color = {"pipe": theme.MUTED, "high": theme.CURVES[3], "low": theme.PRIMARY, "tap": theme.MUTED}[self.model.kind]
        attachment = self.attachment_kind()
        if attachment == "temperature_sensor":
            color = theme.CURVES[3]
        elif attachment == "pressure_sensor":
            color = theme.PRIMARY
        if self.isSelected():
            color = theme.SIMULATION
        ink = QColor(color)
        self.setPen(QPen(ink, 3 if self.isSelected() else 2,
                         Qt.PenStyle.DashLine if self.model.kind == "tap" and attachment != "pressure_sensor"
                         else Qt.PenStyle.SolidLine))
        self.contact_pad.setBrush(ink)
        self.arrow.setBrush(ink)
        self.arrow.setPen(QPen(Qt.PenStyle.NoPen))


class Circuit(QGraphicsView):
    edit_requested = Signal(object)
    position_picked = Signal(object, object)
    move_completed = Signal(object)

    def __init__(self, tr, layout: CircuitLayout, channels, *, editable: bool = False) -> None:
        super().__init__()
        self.tr, self.channels, self.editable = tr, channels, editable
        self.nodes = {}
        self.links = {}
        self.board_names = {}
        self.pick_mode = False
        self.wire_start = None
        self.guide = None
        self.layout_before_drag = None
        self.setScene(QGraphicsScene(self))
        self.setBackgroundBrush(QColor(theme.SURFACE))
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setMouseTracking(editable)
        self.setFrameShape(self.Shape.NoFrame)
        self.setMinimumHeight(280)
        if not editable:
            self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scene().selectionChanged.connect(self.update_selection)
        self.set_layout(layout)

    def node_name(self, node: CircuitNode) -> str:
        kind = {"exchanger": "circuit_rejector", "pressure_sensor": "circuit_pressure_sensor",
                "temperature_sensor": "circuit_temperature_sensor", "flow_meter": "circuit_flow_meter",
                "sensor": "circuit_sensor"}.get(node.kind, node.kind)
        return node.name or self.tr((node.sensor.display_channel or kind) if node.sensor and node.kind != "flow_meter" else kind)

    def symbol_kind(self, node: CircuitNode) -> str:
        if node.kind == "sensor":
            channel = self.channels.get(node.sensor.display_channel)
            return {"Pa": "pressure_sensor", "K": "temperature_sensor"}.get(channel.unit_si if channel else "", "sensor")
        if node.kind == "circuit_junction":
            links = [link for endpoints, link in self.links.items() if node.id in endpoints]
            attachments = [link.attachment_kind() for link in links if link.model.kind == "tap"]
            if attachments and all(kind == "temperature_sensor" for kind in attachments):
                if sum(link.model.kind != "tap" for link in links) == 2:
                    return "circuit_surface_anchor"
        return node.kind

    def refresh_attachment_anchors(self) -> None:
        for item in self.nodes.values():
            if item.node.kind == "circuit_junction":
                item.update_symbol()

    def set_layout(self, layout: CircuitLayout) -> None:
        self.layout_before_drag = None
        self.set_wire_start(None)
        self.nodes.clear()
        self.links.clear()
        self.scene().clear()
        for node in layout.nodes:
            self.add_node(node)
        for link in layout.links:
            self.add_link(link)
        self.refresh_attachment_anchors()
        self.fit_view()

    def add_node(self, node: CircuitNode):
        item = NodeItem(self, node)
        self.nodes[node.id] = item
        self.scene().addItem(item)
        item.refresh(self.sensor_label(node) if node.sensor and node.kind != "flow_meter" else "")
        return item

    def add_link(self, link: CircuitLink):
        item = LinkItem(link, self.nodes[link.start], self.nodes[link.end], self.editable)
        self.links[(link.start, link.end)] = item
        self.scene().addItem(item)
        return item

    def connect_nodes(self, start: str, end: str, kind: str, *, position: QPointF | None = None) -> CircuitLink:
        if start not in self.nodes or end not in self.nodes:
            raise ConfigError("circuit_invalid_link")
        start_node, end_node = self.nodes[start].node, self.nodes[end].node
        for sensor, anchor in ((start_node, end_node), (end_node, start_node)):
            if sensor.kind == "pressure_sensor" and anchor.kind == "exchanger":
                point = position if position is not None else self.nodes[sensor.id].pos()
                return self.attach_pressure_to_condenser(sensor, anchor.id, point)
            if sensor.kind in PIPE_ATTACHMENTS and not self.is_pipe_junction(anchor):
                raise ConfigError(PIPE_ATTACHMENTS[sensor.kind])
        if start_node.kind in TAP_SENSORS or end_node.kind in TAP_SENSORS:
            kind = "tap"
        link = CircuitLink(start, end, kind)
        current = self.layout_document()
        CircuitLayout(current.nodes, (*current.links, link))
        self.add_link(link)
        self.refresh_attachment_anchors()
        return link

    def is_pipe_junction(self, node: CircuitNode) -> bool:
        return node.kind == "circuit_junction" and any(
            node.id in endpoints and item.model.kind != "tap" for endpoints, item in self.links.items()
        )

    def attach_pressure_to_condenser(self, gauge: CircuitNode, condenser: str, position: QPointF) -> CircuitLink:
        pipes = [item for endpoints, item in self.links.items() if condenser in endpoints and item.model.kind != "tap"]
        if not pipes:
            raise ConfigError("circuit_condenser_pipe_required")

        def port_distance(item: LinkItem) -> float:
            port = item.path().pointAtPercent(0 if item.model.start == condenser else 1)
            return hypot(position.x() - port.x(), position.y() - port.y())

        pipe = min(pipes, key=port_distance)
        pipe_ends = {pipe.model.start, pipe.model.end}
        for (start, end), item in self.links.items():
            if item.model.kind == "tap" and gauge.id in (start, end) and pipe_ends.intersection((start, end)):
                return item.model
        path = pipe.path()
        distance = min(38, path.length() / 2)
        along = distance if pipe.model.start == condenser else path.length() - distance
        position_on_pipe = path.pointAtPercent(path.percentAtLength(along))
        self.place_on_pipe(gauge, pipe, position_on_pipe)
        return next(item.model for item in self.links.values() if item.model.end == gauge.id)

    def place_on_pipe(self, node: CircuitNode, item: LinkItem, position) -> NodeItem:
        pipe = item.model
        if pipe.kind == "tap":
            raise ConfigError("circuit_pick_pipe")
        point, horizontal = item.nearest_point(position)
        if any(hypot(point.x() - end.x(), point.y() - end.y()) < 53 for end in (item.start, item.end)):
            raise ConfigError("circuit_pipe_spacing")
        current = self.layout_document()
        previous = self.nodes.get(node.id)
        nodes = current.nodes
        if node.kind in TAP_SENSORS:
            junction = CircuitNode(uuid4().hex, "circuit_junction", point.x(), point.y())
            side = QPointF(0, -65) if horizontal else QPointF(65, 0)
            location = previous.pos() if previous is not None else point + side
            placed = replace(node, x=location.x(), y=location.y())
            nodes = (*(item for item in nodes if item.id != node.id), junction, placed)
            links = (CircuitLink(junction.id, placed.id, "tap"),)
            through = junction.id
        else:
            placed = replace(node, x=point.x(), y=point.y())
            nodes = (*current.nodes, placed)
            links, through = (), placed.id
        replacement = (CircuitLink(pipe.start, through, pipe.kind), CircuitLink(through, pipe.end, pipe.kind))
        remaining = tuple(
            link for link in current.links
            if link != pipe and not (link.kind == "tap" and node.id in (link.start, link.end))
        )
        self.set_layout(CircuitLayout(nodes, (*remaining, *replacement, *links)))
        return self.nodes[placed.id]

    def layout_document(self) -> CircuitLayout:
        nodes = tuple(replace(item.node, x=item.x(), y=item.y()) for item in self.nodes.values())
        return CircuitLayout(nodes, tuple(item.model for item in self.links.values()))

    def remove_selection(self) -> None:
        selected = self.scene().selectedItems()
        nodes = {item.node.id for item in selected if isinstance(item, NodeItem)}
        for endpoints, item in list(self.links.items()):
            if item in selected or nodes.intersection(endpoints):
                self.scene().removeItem(self.links.pop(endpoints))
        for node_id in nodes:
            self.scene().removeItem(self.nodes.pop(node_id))
        self.refresh_attachment_anchors()

    def update_links_for(self, node_id: str) -> None:
        for endpoints, item in self.links.items():
            if node_id in endpoints:
                item.route()

    def update_selection(self) -> None:
        for item in self.links.values():
            item.update_style()

    def set_board_names(self, boards) -> None:
        self.board_names = {board.identifier: board.name for board in boards}

    def sensor_label(self, node: CircuitNode) -> str:
        sensor = node.sensor
        if sensor is None:
            return ""
        source = {
            "logger": "LOGGER",
            "board": self.board_names.get(sensor.board_id, self.tr("circuit_board_missing")),
            "meter": "WT1806R",
            "": self.tr("circuit_source_unset"),
        }[sensor.source]
        return f"{source} · {sensor.input_channel}" if sensor.input_channel else source

    def update_readings(self, measurements, *, by_sensor=False) -> None:
        for item in self.nodes.values():
            sensor = item.node.sensor
            if sensor is None:
                continue
            channel = self.channels.get(sensor.display_channel)
            point = measurements.get(item.node.id if by_sensor else sensor.display_channel)
            valid = point and point.valid and point.value_si is not None
            raw = "N/A"
            if valid:
                raw = (f"{channel.format(point.value_si)} {channel.display_unit}"
                       if channel and point.unit_si == channel.unit_si else f"{point.value_si:.6g} {point.unit_si}")
            binding = self.sensor_label(item.node)
            detail = f"{raw} · {self.tr(str(point.source))}" if valid else (raw if item.node.kind == "flow_meter" else f"{raw} · {binding}")
            reason = (point.invalid_reason if point else None) or "data_offline"
            tooltip = f"{detail} | {binding}" if valid else f"{detail} | {self.tr(reason)}"
            if item.toolTip() != f"{self.node_name(item.node)} · {tooltip}":
                item.refresh(detail, tooltip)

    def fit_view(self) -> None:
        rect = self.scene().itemsBoundingRect().adjusted(-50, -40, 50, 40)
        bounds = rect.united(QRectF(0, 0, 835, 435))
        self.setSceneRect(bounds)
        self.fitInView(bounds, Qt.AspectRatioMode.KeepAspectRatio)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.fit_view()

    def mouseDoubleClickEvent(self, event) -> None:
        if self.editable and not self.pick_mode:
            item = self.itemAt(event.position().toPoint())
            if item is not None and not isinstance(item, NodeItem):
                item = item.parentItem()
            if isinstance(item, NodeItem):
                self.edit_requested.emit(item)
                event.accept()
                return
        super().mouseDoubleClickEvent(event)

    def set_wire_start(self, node) -> None:
        self.wire_start = node
        if self.guide is not None:
            self.scene().removeItem(self.guide)
            self.guide = None
        if node is not None:
            self.guide = self.scene().addPath(QPainterPath(node.pos()), QPen(QColor(theme.PRIMARY), 2, Qt.PenStyle.DashLine))
            self.guide.setZValue(1)

    def mouseMoveEvent(self, event) -> None:
        if self.guide is not None:
            path = QPainterPath(self.wire_start.pos())
            path.lineTo(self.mapToScene(event.position().toPoint()))
            self.guide.setPath(path)
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event) -> None:
        if self.pick_mode and event.button() == Qt.MouseButton.LeftButton:
            position = event.position().toPoint()
            target = None
            for item in self.items(position):
                if target := (item if isinstance(item, (NodeItem, LinkItem)) else item.parentItem()):
                    if isinstance(target, (NodeItem, LinkItem)):
                        break
            self.position_picked.emit(target if isinstance(target, (NodeItem, LinkItem)) else None,
                                      self.mapToScene(position))
            event.accept()
            return
        if self.editable and event.button() == Qt.MouseButton.LeftButton:
            self.layout_before_drag = self.layout_document()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        super().mouseReleaseEvent(event)
        if event.button() != Qt.MouseButton.LeftButton or self.layout_before_drag is None:
            return
        before, self.layout_before_drag = self.layout_before_drag, None
        if any((item.x(), item.y()) != (node.x, node.y)
               for node in before.nodes if (item := self.nodes.get(node.id)) is not None):
            self.move_completed.emit(before)

def scrollable(content: QWidget):
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(area.Shape.NoFrame)
    area.setWidget(content)
    return area
